import asyncio
import threading
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import aiohttp

from rpi_camera_ensemble import API_SCHEMA_VERSION, __version__, naming
from rpi_camera_ensemble.conductor.agent_client import AgentClient
from rpi_camera_ensemble.conductor.models import (
    INCOMPATIBLE_AGENT,
    SELFTEST_UNSUPPORTED,
    UNAUTHORIZED,
    UNREACHABLE,
    WRONG_AGENT,
    AgentConnection,
    AgentResult,
    AgentStatusResponse,
    EnsembleError,
    EnsembleResult,
    agent_features,
)
from rpi_camera_ensemble.config.acquisition import (
    EnsembleAcquisitionConfig,
    posix_acquisition_path,
)
from rpi_camera_ensemble.config.conductor import ConductorConfig
from rpi_camera_ensemble.config.selftest import (
    SELFTEST_FEATURE,
    SELFTEST_FRAMES_DEFAULT,
    SELFTEST_TIMEOUT_S_DEFAULT,
    AgentSelftestRequest,
)
from rpi_camera_ensemble.config.token import API_TOKEN_ENV, resolve_api_token
from rpi_camera_ensemble.utils.log import setup_logging_to_files

# Extra seconds the conductor waits for a fan-out beyond the HTTP timeout, so the
# per-agent timeouts, not the wait, decide the result.
_FAN_OUT_MARGIN_S = 5.0
# Requests `_check_agent` makes one after another; each is bounded by
# `request_timeout`, the whole check by this many timeouts plus the margin.
_SETUP_CHECK_REQUESTS = 3
_SETUP_CHECK_MARGIN_S = 2.0


class Conductor:
    """Central coordinator that manages an ensemble of remote AgentClients.

    Runs a background asyncio event loop in a daemon thread and dispatches
    HTTP commands concurrently to all registered agents. Intended to run on
    the acquisition machine, not on the Raspberry Pis.

    The acquisition commands (``initialize_acquisition``, ``start_preview``,
    ``start_recording``, ``stop_acquisition``, ``reset``) return an ``EnsembleResult``
    with one ``AgentResult`` per agent. By default they raise ``EnsembleError``
    (carrying those results) when the command failed on any agent; with
    ``raise_on_failure=False`` they return the results and the caller decides
    whether to go on without the failed agents (``results.failed`` names them).

    Use as a context manager to ensure clean shutdown, or call
    ``start()`` / ``stop()`` explicitly.
    """

    def __init__(
        self,
        config: ConductorConfig,
        ensemble_config: EnsembleAcquisitionConfig | None = None,
    ):
        self.config = config
        self.agents: dict[str, AgentClient] = {}
        self.ensemble_config = ensemble_config

        # Background threads and event loop
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._session: aiohttp.ClientSession | None = None
        self._shutdown_event = asyncio.Event()
        self._background_tasks: list[asyncio.Task] = []
        self._heartbeat_tasks: dict[str, asyncio.Task] = {}
        # Sessions that started recording or saw a stop attempt; init never reuses
        # them, so each recording has its own UUID
        self._closed_session_uuids: set[UUID] = set()
        # Session the last stop was sent for; `stop()` does not stop it again
        self._stop_sent_for: UUID | None = None
        # Start of the current recording; the recording limit counts from here
        self._recording_started_at: datetime | None = None
        self._lock = threading.Lock()

        # Logging & directories
        self._logger = setup_logging_to_files(
            log_dir=self.config.log_dir,
            log_file_prefix=f"conductor-{self.config.conductor_uuid}",
            max_log_files=self.config.max_log_files,
            log_level=self.config.log_level,
        )
        self._ensure_dirs()

    # Internals
    def _ensure_dirs(self):
        dirs = {
            "log_dir": self.config.log_dir,
            "data_dir": self.config.data_dir,
        }

        missing = [
            name
            for name, path in dirs.items()
            if path is None and name not in {"data_dir"}
        ]
        if missing:
            raise RuntimeError(
                f"Configuration missing required directories: {', '.join(missing)}"
            )

        for name, path in dirs.items():
            if path is None:
                continue
            try:
                Path(path).mkdir(parents=True, exist_ok=True)
            except Exception as e:
                raise RuntimeError(
                    f"Failed to create directory for {name} (`{path}`): {e}"
                ) from e

    # Init from config

    @classmethod
    def from_acquisition_config(
        cls, config: ConductorConfig, ensemble_config: EnsembleAcquisitionConfig
    ) -> "Conductor":
        """Create a Conductor, start background services, and set up the agents.

        Convenience factory equivalent to calling ``__init__``, ``start()``,
        and ``setup_agents()`` in sequence; raises ``EnsembleError`` if an agent
        failed its checks.
        """
        conductor = cls(config, ensemble_config)

        # Start background services
        conductor.start()
        conductor.setup_agents()
        return conductor

    def setup_agents(self, raise_on_failure: bool = True) -> EnsembleResult:
        """Create an ``AgentClient`` per ensemble agent and check each agent.

        Every agent not set up yet is checked concurrently: it must answer
        ``/agent/status``, and its ``/agent/info`` must report this package's
        ``API_SCHEMA_VERSION`` and, when the ensemble entry names an
        ``instance_name``, that name. An agent that passes is added to
        ``self.agents`` and gets a heartbeat task (if enabled); one that fails is
        left out, its result carrying the reason and an ``error_code``
        (``unreachable``, ``incompatible_agent``, ``wrong_agent``, or
        ``unauthorized`` if the agent refuses the API token). The token comes from
        the ensemble config's ``api_token`` or ``$RCE_API_TOKEN``. Each agent's
        checks are bounded as a whole; one that does not finish in time is
        cancelled and reported ``unreachable``, the others still set up.

        Args:
            raise_on_failure: Raise ``EnsembleError`` if any agent failed.

        Returns:
            Per-agent results for every ensemble agent; an agent set up by an
            earlier call succeeds with its stored info.
        """
        if not self.ensemble_config:
            raise ValueError("No ensemble config loaded")

        if not self._session:
            raise RuntimeError("Conductor session not initialized. Call start() first.")

        token = resolve_api_token(self.ensemble_config.api_token)
        results = EnsembleResult()
        pending: dict[str, AgentClient] = {}
        for agent_name, agent_config in self.ensemble_config.agents.items():
            existing = self.agents.get(agent_name)
            if existing is not None:
                results[agent_name] = AgentResult(
                    agent_name=agent_name, success=True, body=existing.connection.info
                )
                continue
            connection = AgentConnection(name=agent_name, address=agent_config.api_url)
            pending[agent_name] = AgentClient(
                connection,
                session=self._session,
                request_timeout=self.config.request_timeout,
                init_timeout=self.config.init_timeout,
                stop_timeout=self.config.stop_timeout,
                token=token,
            )

        ensemble_agents = self.ensemble_config.agents
        budget = (
            _SETUP_CHECK_REQUESTS * self.config.request_timeout + _SETUP_CHECK_MARGIN_S
        )

        async def check_one(client: AgentClient) -> AgentResult:
            expected = ensemble_agents[client.connection.name].instance_name
            try:
                return await asyncio.wait_for(
                    self._check_agent(client, expected), timeout=budget
                )
            except TimeoutError:
                client.connection.ok = False
                return AgentResult(
                    agent_name=client.connection.name,
                    success=False,
                    error=f"no answer from {client.base_url} within {budget:g} s",
                    error_code=UNREACHABLE,
                )

        async def check_all() -> list[AgentResult]:
            return await asyncio.gather(*(check_one(c) for c in pending.values()))

        assert self._loop is not None
        future = asyncio.run_coroutine_threadsafe(check_all(), self._loop)
        checked = future.result(timeout=budget + _FAN_OUT_MARGIN_S)

        for (agent_name, client), result in zip(pending.items(), checked, strict=True):
            results[agent_name] = result
            if result.success:
                self.agents[agent_name] = client
                self._start_heartbeat(client)

        # Keep the ensemble order, whichever agents were set up before
        results = EnsembleResult(
            (name, results[name]) for name in self.ensemble_config.agents
        )
        if results.failed:
            failure = EnsembleError("setup_agents", results)
            self._logger.error(str(failure))
            if raise_on_failure:
                raise failure
        self._logger.info(f"Agent connections setup complete (n={len(self.agents)})")
        return results

    @staticmethod
    async def _check_agent(
        client: AgentClient, expected_name: str | None
    ) -> AgentResult:
        """Check that an agent answers and speaks this API; see ``setup_agents``."""
        name = client.connection.name

        def failed(error: str, code: str, status: int | None = None) -> AgentResult:
            return AgentResult(
                agent_name=name,
                success=False,
                status_code=status,
                error=error,
                error_code=code,
            )

        try:
            await client.get_agent_status()
        except Exception as e:  # noqa: BLE001
            client.connection.ok = False
            return failed(
                f"not reachable at {client.base_url}: {type(e).__name__}: {e}",
                UNREACHABLE,
                getattr(e, "status", None),
            )

        try:
            info = await client.get_agent_info()
        except aiohttp.ClientResponseError as e:
            if e.status == 404:
                return failed(
                    "agent has no /agent/info (older rpi-camera-ensemble); "
                    f"update it to API schema version {API_SCHEMA_VERSION}",
                    INCOMPATIBLE_AGENT,
                    e.status,
                )
            return failed(f"/agent/info failed: {e}", UNREACHABLE, e.status)
        except Exception as e:  # noqa: BLE001
            return failed(f"/agent/info failed: {type(e).__name__}: {e}", UNREACHABLE)

        version = info.get("api_schema_version") if isinstance(info, dict) else None
        if version != API_SCHEMA_VERSION:
            return failed(
                f"agent speaks API schema version {version} "
                f"(rce {info.get('rce_version')}), the conductor "
                f"{API_SCHEMA_VERSION} (rce {__version__}); "
                "install the same release on both",
                INCOMPATIBLE_AGENT,
            )
        reported = info.get("instance_name")
        if expected_name is not None and reported != expected_name:
            return failed(
                f"agent at {client.base_url} is {reported!r}, "
                f"the ensemble entry names {expected_name!r}",
                WRONG_AGENT,
            )

        # /agent/config needs the token, so this finds a missing or wrong one now
        # rather than at the first command
        try:
            await client.get_agent_config()
        except aiohttp.ClientResponseError as e:
            if e.status == 401:
                return failed(
                    "agent requires an API token and refused this one; set "
                    f"api_token in the ensemble config or ${API_TOKEN_ENV}",
                    UNAUTHORIZED,
                    e.status,
                )
            return failed(f"/agent/config failed: {e}", UNREACHABLE, e.status)
        except Exception as e:  # noqa: BLE001
            return failed(f"/agent/config failed: {type(e).__name__}: {e}", UNREACHABLE)
        return AgentResult(agent_name=name, success=True, status_code=200, body=info)

    def to_acquisition_template(self) -> EnsembleAcquisitionConfig:
        """Return a deep copy of the ensemble config with session data stripped out."""
        if not self.ensemble_config:
            raise ValueError("No ensemble config loaded")
        return self.ensemble_config.model_copy(deep=True)

    def config_to_file(
        self, filepath: str | Path, conductor_filepath: str | Path | None = None
    ):
        """Save ensemble config to YAML; also saves conductor config if path given."""
        if not self.ensemble_config:
            raise ValueError("No ensemble config to save")
        self.ensemble_config.to_session_metadata_yaml(filepath)
        if conductor_filepath is not None:
            self.config.to_yaml(conductor_filepath)

    # Context manager and lifecycle

    def __enter__(self) -> "Conductor":
        if self._loop is None:
            self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.stop()

    def start(self):
        """Start the background event loop, HTTP session, and monitoring tasks."""
        self._logger.info("Starting background services...")

        self._shutdown_event = asyncio.Event()
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_background_loop, daemon=True)
        self._thread.start()

        time.sleep(0.1)  # Wait for loop to be ready

        # Initialize shared session
        future = asyncio.run_coroutine_threadsafe(self._setup_session(), self._loop)
        future.result(timeout=5)

        # Start background tasks
        future = asyncio.run_coroutine_threadsafe(
            self._start_background_tasks(), self._loop
        )
        future.result(timeout=5)

        self._logger.info("Background services started")

    def _run_background_loop(self):
        """Background thread running event loop."""
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    async def _setup_session(self):
        """Initialize shared HTTP session."""
        self._session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=self.config.request_timeout)
        )
        self._logger.info("Shared session created")

    def _start_heartbeat(self, agent: AgentClient) -> None:
        """Start the heartbeat task for one agent (once per agent)."""
        if not self.config.enable_heartbeat or self._loop is None:
            return
        name = agent.connection.name
        if name in self._heartbeat_tasks:
            return

        async def create() -> asyncio.Task:
            return asyncio.create_task(self._task_for_heartbeat(agent))

        task = asyncio.run_coroutine_threadsafe(create(), self._loop).result(timeout=5)
        self._heartbeat_tasks[name] = task
        self._background_tasks.append(task)

    async def _start_background_tasks(self):
        """Start background monitoring tasks (heartbeats start in setup_agents)."""
        # Start recording limit monitor if configured
        if getattr(self.config, "max_recording_duration_sec", None):
            task = asyncio.create_task(self._task_for_recording_limits())
            self._background_tasks.append(task)

        self._logger.debug(f"Started {len(self._background_tasks)} background tasks")

    def stop(self):
        """Stop all agents, cancel background tasks, close the HTTP session and loop.

        Idempotent: a conductor that is not started (or already stopped) does nothing.
        """
        if self._loop is None:
            return
        self._logger.info("Shutting down...")

        # Signal shutdown to background tasks
        if self._shutdown_event and self._loop:
            self._loop.call_soon_threadsafe(self._shutdown_event.set)

        # Stop all agents first, unless the session was already stopped
        if self.agents and self.stop_pending:
            try:
                self.stop_acquisition(raise_on_failure=False)
            except Exception as e:
                self._logger.error(f"Error stopping agents: {e}")

        # Cancel background tasks
        if self._background_tasks and self._loop:

            async def cancel_tasks():
                for task in self._background_tasks:
                    task.cancel()
                await asyncio.gather(*self._background_tasks, return_exceptions=True)

            future = asyncio.run_coroutine_threadsafe(cancel_tasks(), self._loop)
            try:
                future.result(timeout=5)
            except Exception as e:
                self._logger.error(f"Error canceling tasks: {e}")

        # Cleanup
        if self._loop:
            future = asyncio.run_coroutine_threadsafe(self._cleanup(), self._loop)
            try:
                future.result(timeout=5)
            except Exception as e:
                self._logger.error(f"Error during cleanup: {e}")

        # Stop loop
        if self._loop and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)

        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2)

        # A loop that is never closed warns "unclosed event loop" when collected
        if self._thread is not None and self._thread.is_alive():
            self._logger.warning("Background loop did not stop; left unclosed")
        elif not self._loop.is_closed():
            self._loop.close()
        self._loop = None
        self._thread = None
        self._session = None
        self._background_tasks = []
        self._heartbeat_tasks = {}

        self._logger.info("Shutdown complete")

    async def _cleanup(self):
        """Cleanup resources."""
        if self._session:
            await self._session.close()
            self._logger.debug("Session closed")

    # Generic concurrent executor

    def _execute_concurrent(
        self, method_name: str, *args, _timeout: float | None = None, **kwargs
    ) -> dict[str, Any]:
        """
        Execute an async method concurrently across all agents.
        Returns dict mapping agent names to results.

        ``_timeout`` is the HTTP timeout of the call (default ``request_timeout``).
        """

        async def gather():
            tasks = [
                getattr(agent, method_name)(*args, **kwargs)
                for agent in self.agents.values()
            ]
            results = await asyncio.gather(*tasks, return_exceptions=True)

            output = {}
            # for (_, agent), result in zip(self.agents.items(), results):
            #     if isinstance(result, Exception):
            #         output[agent.connection.name] = {"error": str(result)}
            #     else:
            #         output[agent.connection.name] = result

            for (agent_name, _agent), result in zip(
                self.agents.items(), results, strict=False
            ):
                if isinstance(result, Exception):
                    output[agent_name] = {"error": str(result)}
                else:
                    output[agent_name] = result

            return output

        timeout = _timeout if _timeout is not None else self.config.request_timeout
        assert self._loop is not None
        future = asyncio.run_coroutine_threadsafe(gather(), self._loop)
        return future.result(timeout=timeout + _FAN_OUT_MARGIN_S)

    def _run_command(
        self,
        operation: str,
        call: Callable[[AgentClient], Awaitable[AgentResult]],
        timeout: float,
        raise_on_failure: bool,
        agents: list[str] | None = None,
    ) -> EnsembleResult:
        """Run one acquisition command on every agent (or on ``agents``) concurrently.

        An exception from an agent's call becomes a failed ``AgentResult`` for that
        agent, so every agent always has a result.
        """
        targets = {
            name: agent
            for name, agent in self.agents.items()
            if agents is None or name in agents
        }

        async def gather() -> list[Any]:
            return await asyncio.gather(
                *(call(agent) for agent in targets.values()),
                return_exceptions=True,
            )

        assert self._loop is not None
        future = asyncio.run_coroutine_threadsafe(gather(), self._loop)
        raw = future.result(timeout=timeout + _FAN_OUT_MARGIN_S)

        results = EnsembleResult()
        for name, result in zip(targets, raw, strict=True):
            if isinstance(result, AgentResult):
                results[name] = result
            else:
                error = (
                    f"{type(result).__name__}: {result}"
                    if isinstance(result, BaseException)
                    else f"unexpected result {result!r}"
                )
                results[name] = AgentResult(agent_name=name, success=False, error=error)

        if results.failed:
            failure = EnsembleError(operation, results)
            self._logger.error(str(failure))
            if raise_on_failure:
                raise failure
        else:
            self._logger.info(f"{operation} succeeded on {len(results)} agents")
        return results

    # Coordinated operations (operate on all agents by default)

    @property
    def stop_pending(self) -> bool:
        """True if a session was initialized and no stop was sent for it yet."""
        session = self.ensemble_config.session if self.ensemble_config else None
        return session is not None and session.acquisition_uuid != self._stop_sent_for

    def _close_session(self) -> None:
        """Stop the current session from being reused by a later init."""
        session = self.ensemble_config.session if self.ensemble_config else None
        if session is not None:
            self._closed_session_uuids.add(session.acquisition_uuid)

    def initialize_acquisition(
        self,
        acquisition_path: str | Path,
        acquisition_name: str,
        raise_on_failure: bool = True,
        agents: list[str] | None = None,
    ) -> EnsembleResult:
        """Send per-agent acquisition config to all agents (or to ``agents``) without
        starting recording.

        Reuses the current session if it is still init-only (no recording started,
        no stop attempted) and has the same path and name, so a retry after a
        partial init keeps one UUID; otherwise generates a fresh session (UUID and
        start time). Saves YAML configs to ``data_dir`` if configured, and POSTs the
        per-agent request to each agent's init endpoint.

        Args:
            acquisition_path: Relative subdirectory for output files on each agent.
            acquisition_name: Base name for all output files in this session.
            raise_on_failure: Raise ``EnsembleError`` if any agent failed.
            agents: Only these agents (default: every agent).

        Returns:
            Per-agent results.
        """
        if not self.ensemble_config:
            raise ValueError("No ensemble config loaded")

        # Generate session if needed
        session = self.ensemble_config.session
        reuse = (
            session is not None
            and session.acquisition_uuid not in self._closed_session_uuids
            and session.acquisition_path.as_posix()
            == posix_acquisition_path(acquisition_path)
            and session.acquisition_name == acquisition_name
        )
        if not reuse:
            self.ensemble_config.initialize_session(
                acquisition_path=acquisition_path,
                acquisition_name=acquisition_name,
            )

        # Save configs to data_dir if configured
        if self.config.data_dir is not None:
            session = self.ensemble_config.session
            assert session is not None
            timestamp = naming.timestamp_str(session.acquisition_start_time)
            acq_dir = Path(self.config.data_dir) / acquisition_path
            acq_dir.mkdir(parents=True, exist_ok=True)

            def config_path(filetype: str) -> Path:
                return acq_dir / naming.file_name(
                    acquisition_name, naming.CONDUCTOR, timestamp, filetype
                )

            self.config_to_file(
                filepath=config_path(naming.ENSEMBLE),
                conductor_filepath=config_path(naming.CONDUCTOR_CFG),
            )
            self._logger.info(f"Configs saved to {acq_dir}")

        ensemble_config = self.ensemble_config

        async def init_agent(agent: AgentClient) -> AgentResult:
            request = ensemble_config.get_agent_request(agent.connection.name)
            return await agent.initialize_acquisition(request.to_dict())

        return self._run_command(
            "initialize_acquisition",
            init_agent,
            self.config.init_timeout,
            raise_on_failure,
            agents,
        )

    def start_preview(
        self, raise_on_failure: bool = True, agents: list[str] | None = None
    ) -> EnsembleResult:
        """Start camera preview on all agents, or on ``agents`` (allows auto-exposure
        to settle)."""
        return self._run_command(
            "start_preview",
            lambda agent: agent.start_preview(),
            self.config.request_timeout,
            raise_on_failure,
            agents,
        )

    def start_recording(
        self, raise_on_failure: bool = True, agents: list[str] | None = None
    ) -> EnsembleResult:
        """Begin video recording and TTL emission on all agents (or on ``agents``)
        concurrently.

        Closes the session for reuse and starts the recording limit timer.
        """
        self._close_session()
        self._recording_started_at = datetime.now()
        return self._run_command(
            "start_recording",
            lambda agent: agent.start_recording(),
            self.config.request_timeout,
            raise_on_failure,
            agents,
        )

    def stop_acquisition(self, raise_on_failure: bool = True) -> EnsembleResult:
        """Stop recording and preview on all agents; passes the session UUID as a guard.

        Returns:
            Per-agent results; an agent whose acquisition has another UUID refuses
            the stop (HTTP 409) and keeps recording.
        """
        # Get acquisition UUID from session if available
        acquisition_uuid = None
        if self.ensemble_config:
            session = getattr(self.ensemble_config, "session", None)
            if session:
                acquisition_uuid = getattr(session, "acquisition_uuid", None)

        # A stop attempt ends the session, whatever the agents answer
        self._close_session()
        self._recording_started_at = None
        self._stop_sent_for = acquisition_uuid

        # Pass the UUID to all agents
        return self._run_command(
            "stop_acquisition",
            lambda agent: agent.stop(acquisition_uuid=acquisition_uuid),
            self.config.stop_timeout,
            raise_on_failure,
        )

    def reset(self, raise_on_failure: bool = True) -> EnsembleResult:
        """End any acquisition on every agent, whatever its UUID, and clear ``failed``.

        For an acquisition left by another conductor (a killed host process): each
        agent stops it first, so its files are saved, and returns to ``idle``. Ends
        this conductor's own session too, so ``stop()`` sends no stop for it.

        Returns:
            Per-agent results; an agent fails only when its acquisition process is
            still alive after SIGKILL, or it could not be reached.
        """
        session = self.ensemble_config.session if self.ensemble_config else None
        self._close_session()
        self._recording_started_at = None
        if session is not None:
            self._stop_sent_for = session.acquisition_uuid
        return self._run_command(
            "reset",
            lambda agent: agent.reset(),
            self.config.stop_timeout,
            raise_on_failure,
        )

    def selftest(
        self,
        frames: int = SELFTEST_FRAMES_DEFAULT,
        timeout_s: float = SELFTEST_TIMEOUT_S_DEFAULT,
        agents: list[str] | None = None,
        raise_on_failure: bool = True,
    ) -> EnsembleResult:
        """Run the camera selftest on every set-up agent (or on ``agents``).

        Each agent opens its camera with its ensemble camera config, checks
        ``frames`` frames within ``timeout_s``, and closes it: no file, no TTL
        pulse, no session. ``result.body["selftest"]`` holds each agent's result
        (frames, measured fps, reason). An agent that does not list the selftest in
        its capabilities fails with ``selftest_unsupported`` without a request; one
        that holds an acquisition refuses it (409, ``wrong_state``).
        """
        if not self.ensemble_config:
            raise ValueError("No ensemble config loaded")
        # Out-of-range values fail here, before any agent is contacted
        AgentSelftestRequest(frames=frames, timeout_s=timeout_s)
        names = [n for n in self.agents if agents is None or n in agents]
        supported = [
            n
            for n in names
            if SELFTEST_FEATURE in agent_features(self.agents[n].connection.info)
        ]
        ensemble_agents = self.ensemble_config.agents
        timeout = self.config.init_timeout + timeout_s

        async def selftest_agent(agent: AgentClient) -> AgentResult:
            camera_config = ensemble_agents[agent.connection.name].camera_config
            request = {
                "camera_config": camera_config.model_dump(mode="json"),
                "frames": frames,
                "timeout_s": timeout_s,
            }
            return await agent.selftest(request, timeout=timeout)

        results = (
            self._run_command(
                "selftest", selftest_agent, timeout, False, agents=supported
            )
            if supported
            else EnsembleResult()
        )
        for name in names:
            if name not in supported:
                results[name] = AgentResult(
                    agent_name=name,
                    success=False,
                    error=f"agent {name} has no camera selftest (older release)",
                    error_code=SELFTEST_UNSUPPORTED,
                )
        results = EnsembleResult((name, results[name]) for name in names)
        if results.failed and raise_on_failure:
            raise EnsembleError("selftest", results)
        return results

    # Monitoring

    def acquisition_status(self) -> dict[str, dict[str, Any]]:
        """Poll acquisition status from every agent and return raw response dicts."""
        return self._execute_concurrent("get_acquisition_status")

    def agent_status(self) -> list[AgentStatusResponse]:
        """Poll status from all agents; return ``AgentStatusResponse`` objects."""
        results = self._execute_concurrent("get_agent_status")

        responses = []
        for agent_name, result in results.items():
            if isinstance(result, dict) and "error" in result:
                responses.append(
                    AgentStatusResponse(
                        agent_name=agent_name,
                        ok=False,
                        error=result["error"],
                        timestamp=datetime.now(),
                    )
                )
            else:
                responses.append(
                    AgentStatusResponse(
                        agent_name=agent_name,
                        ok=True,
                        status=result,
                        timestamp=datetime.now(),
                    )
                )

        return responses

    def agent_status_cached(self) -> bool:
        """Return ``True`` if the last heartbeat found all agents healthy (cached)."""
        with self._lock:
            return all(agent.connection.ok for agent in self.agents.values())

    def get_agent_by_name(self, agent_name: str) -> AgentClient | None:
        """Return the ``AgentClient`` for ``agent_name``, or ``None`` if not found."""
        for _, agent in self.agents.items():
            if agent.connection.name == agent_name:
                return agent
        return None

    # Background tasks

    async def _task_for_heartbeat(self, agent: AgentClient):
        """Background heartbeat for one agent."""
        interval = self.config.heartbeat_interval

        while not self._shutdown_event.is_set():
            try:
                await agent.is_online()
            except Exception as e:
                self._logger.error(f"Heartbeat error for {agent.connection.name}: {e}")

            try:
                await asyncio.wait_for(self._shutdown_event.wait(), timeout=interval)
                break
            except TimeoutError:
                continue

    async def _task_for_recording_limits(self) -> None:
        """Stop all agents when a recording exceeds ``max_recording_duration_sec``.

        Counts from ``start_recording`` (preview time is not counted), separately
        for each recording, and keeps watching after it enforced the limit.
        """
        max_duration = getattr(self.config, "max_recording_duration_sec", None)
        if not max_duration:
            return

        check_interval = getattr(self.config, "heartbeat_interval", 5.0)
        warned_for: datetime | None = None  # recording the 90% warning was for

        while not self._shutdown_event.is_set():
            try:
                session = getattr(self.ensemble_config, "session", None)
                start_time = self._recording_started_at

                if start_time:
                    elapsed = (datetime.now() - start_time).total_seconds()
                    remaining = max_duration - elapsed

                    if elapsed >= max_duration:
                        self._logger.warning(
                            f"Max recording duration exceeded: "
                            f"{elapsed:.1f}s / {max_duration}s. Stopping all agents."
                        )
                        acquisition_uuid = getattr(session, "acquisition_uuid", None)
                        self._close_session()
                        self._recording_started_at = None
                        self._stop_sent_for = acquisition_uuid
                        await asyncio.gather(
                            *[
                                agent.stop(acquisition_uuid=acquisition_uuid)
                                for agent in self.agents.values()
                            ],
                            return_exceptions=True,
                        )
                    elif elapsed >= max_duration * 0.9 and warned_for != start_time:
                        self._logger.warning(
                            "90% of max recording duration reached: "
                            f"{elapsed:.1f}s / {max_duration}s "
                            f"({remaining:.1f}s remaining)"
                        )
                        warned_for = start_time
            except Exception as e:
                self._logger.error(f"Error checking recording limits: {e}")

            try:
                await asyncio.wait_for(
                    self._shutdown_event.wait(), timeout=check_interval
                )
                break
            except TimeoutError:
                continue
