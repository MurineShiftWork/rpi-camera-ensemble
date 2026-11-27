"""Camera backend for the ``msw.camera`` plugin contract (``msw-plugin-api``).

``RceBackend`` drives the agents of one ensemble YAML through a ``Conductor`` and
reports one ``UnitResult`` per camera. A unit is one agent: its name is the agent's
``camera_config.description`` and its hardware id is the agent's host.

Agent failures never raise: every command runs with ``raise_on_failure=False`` and
each ``AgentResult`` becomes the unit's result. Only invalid settings or units raise
(``CameraConfigError``, from ``configure``).

An agent that does not answer during ``preflight`` is reported ``missing``; one the
conductor refuses at setup (another API schema version or instance name) is reported
``failed`` with the conductor's ``error_code``. Either is left out of the ensemble
config the conductor uses, so it is never sent a command or written into the session
YAML. An agent whose ``/agent/info`` lists no camera sensor
(``capabilities.camera_models``, read without opening the camera) is reported
``failed`` with ``no_camera``, unless its camera config uses the ``fake`` backend. An
idle agent that lists the camera selftest in its capabilities then runs it (camera
opened, a burst of frames checked, camera closed; no file, no TTL pulse) and is
``failed`` at step ``selftest`` when it does not pass; older agents get only the
checks above. An agent that answers but still holds an acquisition (a host process
killed mid-session leaves its agents recording) is reported ``failed`` with
``agent_busy``, or ``agent_failed`` for a dead acquisition process, naming that
acquisition; preflight never ends it. ``reset`` does: it ends whatever acquisition
each agent holds, its files saved (structurally the ``ResettableCameraBackend``
protocol of ``msw-plugin-api``, not imported, so no newer release is required).
The videos stay on the Pis, so ``files`` is empty and ``extra`` names the host and
the acquisition path under the agent's data root.

Requires the ``msw`` extra.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from msw_plugin_api.camera import (
    UNIT_FAILED,
    UNIT_MISSING,
    UNIT_READY,
    UNIT_RECORDING,
    UNIT_STOPPED,
    CameraConfigError,
    CameraTarget,
    CameraUnitSpec,
    UnitResult,
)
from pydantic import SecretStr

from rpi_camera_ensemble import __version__
from rpi_camera_ensemble.conductor.agent_client import agent_base_url
from rpi_camera_ensemble.conductor.models import (
    UNREACHABLE,
    AgentResult,
    agent_features,
)
from rpi_camera_ensemble.config.acquisition import EnsembleAcquisitionConfig
from rpi_camera_ensemble.config.camera.camera import CameraBackend
from rpi_camera_ensemble.config.conductor import ConductorConfig
from rpi_camera_ensemble.config.selftest import SELFTEST_FEATURE

log = logging.getLogger(__name__)

SETTINGS_KEYS = frozenset({"config", "data_dir", "token"})

# Error codes for failures without an agent reply code. Agent replies carry
# `wrong_state`, `uuid_mismatch`, `invalid_request`, `acquisition_failed` or
# `insufficient_storage`; older agents only give the HTTP status. Setup failures
# carry `unreachable`, `incompatible_agent` or `wrong_agent`.
CONDUCTOR_ERROR = "conductor_error"
AGENT_UNHEALTHY = "agent_unhealthy"
# Preflight: the agent still holds an acquisition (initialized, previewing,
# recording, stopping), or its acquisition process died and needs a reset.
AGENT_BUSY = "agent_busy"
AGENT_FAILED = "agent_failed"
RESET_HINT = "run `msw cameras reset --setup <setup>` to save its files and end it"
# Preflight: the agent's /agent/info lists no camera sensor (none connected, or the
# kernel did not register it), or the info was not read.
NO_CAMERA = "no_camera"
# A camera that recorded no frame (after start, or by the stop), or whose frames had
# stopped when it was stopped.
NO_FRAMES = "no_frames"
# Seconds to wait for the first recorded frame of every camera after start_recording.
FIRST_FRAME_TIMEOUT_S = 10.0
FRAME_POLL_S = 0.25
_CODE_BY_STATUS = {
    401: "unauthorized",
    409: "wrong_state",
    422: "invalid_request",
    503: "acquisition_failed",
    507: "insufficient_storage",
}

ConductorFactory = Callable[[ConductorConfig, EnsembleAcquisitionConfig], Any]


def _default_conductor_factory(
    config: ConductorConfig, ensemble_config: EnsembleAcquisitionConfig
) -> Any:
    from rpi_camera_ensemble.conductor.conductor import Conductor

    return Conductor(config=config, ensemble_config=ensemble_config)


def agent_host(api_url: str) -> str:
    """Host name of an agent's API URL, lower case."""
    return (urlsplit(agent_base_url(api_url)).hostname or "").lower()


def _error_code(result: AgentResult) -> str:
    code = result.error_code or (result.body or {}).get("error_code")
    if code:
        return str(code)
    if result.status_code is None:
        return UNREACHABLE
    return _CODE_BY_STATUS.get(result.status_code, "agent_error")


class _Unit:
    """One camera unit and the agent that drives it."""

    def __init__(self, name: str, agent: str, host: str) -> None:
        self.name = name
        self.agent = agent
        self.host = host
        # set by preflight when the agent did not answer
        self.missing_error: str | None = None
        # set by preflight when the conductor refused the agent at setup
        self.refused: AgentResult | None = None
        # the agent's /agent/info body, read at setup
        self.info: dict[str, Any] | None = None

    @property
    def excluded(self) -> bool:
        """Left out of the conductor's ensemble: missing or refused at setup."""
        return self.missing_error is not None or self.refused is not None


class RceBackend:
    """Raspberry Pi camera ensemble as one ``msw.camera`` camera group.

    Settings:
        config: Path to the ensemble YAML (required).
        data_dir: Conductor data dir, where each acquisition's ensemble and
            conductor YAML are saved under the behaviour acquisition folder.
            Defaults to ``output_dir`` if the host passed one, else the
            conductor's default (no copy saved).
        token: Agent API token. Defaults to the ensemble YAML's ``api_token``,
            else ``$RCE_API_TOKEN``. Never written to the saved YAML.

    Args:
        output_dir: Host output directory, the default ``data_dir``.
        conductor_factory: Builds the conductor from its config and the ensemble
            config; replaces ``Conductor`` (for tests).
    """

    acq_type = "video_rce"
    version = __version__

    def __init__(
        self,
        output_dir: str | Path | None = None,
        *,
        conductor_factory: ConductorFactory | None = None,
    ) -> None:
        self._output_dir = output_dir
        self._factory = conductor_factory or _default_conductor_factory
        self._ensemble: EnsembleAcquisitionConfig | None = None
        self._data_dir: Path | None = None
        self._units: list[_Unit] = []
        self._conductor: Any = None
        self._target: CameraTarget | None = None
        self._stop_results: list[UnitResult] | None = None
        # agent -> its failed result at the last preflight; start leaves these out
        self._preflight_failed: dict[str, UnitResult] = {}

    # configure

    def configure(
        self, settings: Mapping[str, Any], units: list[CameraUnitSpec]
    ) -> None:
        """Load the ensemble YAML and match each unit to one agent."""
        unknown = sorted(set(settings) - SETTINGS_KEYS)
        if unknown:
            raise CameraConfigError(
                f"unknown rce settings {unknown}; expected {sorted(SETTINGS_KEYS)}"
            )
        config = settings.get("config")
        if not config:
            raise CameraConfigError("rce setting 'config' (ensemble YAML) is required")
        try:
            ensemble = EnsembleAcquisitionConfig.from_yaml(Path(config).expanduser())
        except Exception as e:
            raise CameraConfigError(f"cannot load ensemble config {config}: {e}") from e

        data_dir = settings.get("data_dir") or self._output_dir
        self._data_dir = Path(data_dir).expanduser() if data_dir else None
        token = settings.get("token")
        if token:
            ensemble.api_token = SecretStr(str(token))

        by_description: dict[str, list[str]] = {}
        for agent, agent_config in ensemble.agents.items():
            description = agent_config.camera_config.description.strip()
            by_description.setdefault(description, []).append(agent)

        if units:
            matched = [
                self._match_unit(unit, ensemble, by_description) for unit in units
            ]
        else:
            matched = []
            for agent, agent_config in ensemble.agents.items():
                description = agent_config.camera_config.description.strip()
                if not description:
                    raise CameraConfigError(
                        f"rce agent {agent!r} has no camera_config.description; "
                        "name the units or give every agent a description"
                    )
                matched.append(
                    _Unit(description, agent, agent_host(agent_config.api_url))
                )

        names = [unit.name for unit in matched]
        duplicates = sorted({name for name in names if names.count(name) > 1})
        if duplicates:
            raise CameraConfigError(f"rce camera names are not unique: {duplicates}")

        # Agents no unit names are dropped, so they are never contacted
        selected = {unit.agent for unit in matched}
        self._ensemble = ensemble.model_copy(
            update={
                "agents": {
                    name: agent
                    for name, agent in ensemble.agents.items()
                    if name in selected
                }
            }
        )
        self._units = matched

    @staticmethod
    def _match_unit(
        unit: CameraUnitSpec,
        ensemble: EnsembleAcquisitionConfig,
        by_description: dict[str, list[str]],
    ) -> _Unit:
        if unit.settings:
            raise CameraConfigError(
                f"rce camera {unit.name!r} takes no per-camera settings, "
                f"got {sorted(unit.settings)}"
            )
        agents = by_description.get(unit.name.strip(), [])
        if len(agents) != 1:
            found = "no agent" if not agents else f"agents {agents}"
            raise CameraConfigError(
                f"rce camera {unit.name!r} must match exactly one agent's "
                f"camera_config.description, found {found}"
            )
        agent = agents[0]
        host = agent_host(ensemble.agents[agent].api_url)
        if unit.hw_id and unit.hw_id.strip().lower() != host:
            raise CameraConfigError(
                f"rce camera {unit.name!r}: hw_id {unit.hw_id!r} does not match "
                f"agent {agent!r} host {host!r}"
            )
        return _Unit(unit.name, agent, host)

    # results

    def _extra(self, unit: _Unit, **more: Any) -> dict[str, Any]:
        extra: dict[str, Any] = {"host": unit.host, "agent": unit.agent}
        if self._target is not None:
            extra["acquisition_path"] = self._target.host_relpath
            extra["acquisition_name"] = self._target.host_name
        extra.update(more)
        return extra

    def _result(
        self, unit: _Unit, state: str, error: str = "", error_code: str = "", **more
    ) -> UnitResult:
        return UnitResult(
            name=unit.name,
            ok=state not in (UNIT_FAILED, UNIT_MISSING),
            state=state,
            error=error,
            error_code=error_code,
            extra=self._extra(unit, **more),
        )

    def _excluded(self, unit: _Unit) -> UnitResult:
        """Result of a unit whose agent was left out at setup."""
        if unit.refused is not None:
            return self._failed(unit, "setup_agents", unit.refused)
        return self._result(
            unit, UNIT_MISSING, unit.missing_error or "agent not reachable", UNREACHABLE
        )

    def _all_failed(self, error: Exception, step: str) -> list[UnitResult]:
        log.error("rce %s failed: %s", step, error, exc_info=True)
        return [
            self._excluded(unit)
            if unit.excluded
            else self._result(
                unit,
                UNIT_FAILED,
                f"{type(error).__name__}: {error}",
                CONDUCTOR_ERROR,
                step=step,
            )
            for unit in self._units
        ]

    # conductor

    def _require_configured(self) -> EnsembleAcquisitionConfig:
        if self._ensemble is None:
            raise RuntimeError("RceBackend.configure() was not called")
        return self._ensemble

    def _connect(self) -> Any:
        """Create and start a conductor and set up every agent it accepts.

        An agent that does not answer is marked missing, one the conductor
        refuses is marked refused; both are removed from the conductor's ensemble
        config and setup goes on with the others.
        """
        ensemble = self._require_configured().model_copy(deep=True)
        for unit in self._units:
            unit.missing_error = None
            unit.refused = None
            unit.info = None

        conductor_config = ConductorConfig(data_dir=self._data_dir)
        root = logging.getLogger()
        handlers, level = list(root.handlers), root.level
        try:
            conductor = self._factory(conductor_config, ensemble)
        finally:
            # The conductor adds a console handler to the root logger and sets its
            # level; the host owns console logging, so undo both.
            for handler in list(root.handlers):
                if handler not in handlers and type(handler) is logging.StreamHandler:
                    root.removeHandler(handler)
            root.setLevel(level)
        self._conductor = conductor
        conductor.start()

        results = conductor.setup_agents(raise_on_failure=False)
        for unit in self._units:
            result = results.get(unit.agent)
            if result is not None and result.success:
                unit.info = result.body
        for agent in results.failed:
            result = results[agent]
            log.warning("rce agent %s left out: %s", agent, result.error)
            for unit in self._units:
                if unit.agent != agent:
                    continue
                if result.error_code == UNREACHABLE:
                    unit.missing_error = result.error or "agent not reachable"
                else:
                    unit.refused = result
            ensemble.agents.pop(agent, None)
        return conductor

    def _disconnect(self) -> None:
        # a preflight result holds only for the conductor it was read with
        self._preflight_failed = {}
        conductor, self._conductor = self._conductor, None
        if conductor is None:
            return
        try:
            conductor.stop()
        except Exception:
            log.warning("rce conductor did not stop cleanly", exc_info=True)

    # contract

    def preflight(self) -> list[UnitResult]:
        """Set up the agents and read each one's status; only an idle agent with a
        camera sensor (and a passed selftest, where the agent has one) is ready.

        An agent that reports no camera model is failed (``no_camera``). An agent
        still holding an acquisition is failed, never reset here.
        """
        self._require_configured()
        self._disconnect()
        try:
            conductor = self._connect()
            statuses = (
                {s.agent_name: s for s in conductor.agent_status()}
                if conductor.agents
                else {}
            )
            acquisitions = conductor.acquisition_status() if conductor.agents else {}
        except Exception as e:
            return self._all_failed(e, "preflight")

        results = []
        for unit in self._units:
            if unit.excluded:
                results.append(self._excluded(unit))
                continue
            status = statuses.get(unit.agent)
            if status is None or not status.ok:
                error = status.error if status is not None else "no status"
                results.append(
                    self._result(unit, UNIT_FAILED, error or "no status", UNREACHABLE)
                )
                continue
            threads = (status.status or {}).get("status") or {}
            dead = sorted(name for name, alive in threads.items() if not alive)
            if dead:
                results.append(
                    self._result(
                        unit,
                        UNIT_FAILED,
                        f"agent threads not running: {dead}",
                        AGENT_UNHEALTHY,
                    )
                )
                continue
            no_camera = self._no_camera_result(unit)
            if no_camera is not None:
                results.append(no_camera)
                continue
            results.append(self._idle_result(unit, acquisitions.get(unit.agent)))
        results = self._with_selftest(conductor, results)
        self._preflight_failed = {
            unit.agent: result
            for unit, result in zip(self._units, results, strict=True)
            if not unit.excluded and not result.ok
        }
        return results

    def _with_selftest(
        self, conductor: Any, results: list[UnitResult]
    ) -> list[UnitResult]:
        """Run the agents' selftest on the ready units that offer it; a unit whose
        selftest fails, or cannot be run, is failed. Others are left as they are."""
        ready = {
            unit.agent: i
            for i, (unit, result) in enumerate(zip(self._units, results, strict=True))
            if result.state == UNIT_READY
            and SELFTEST_FEATURE in agent_features(unit.info)
        }
        if not ready:
            return results
        try:
            outcome = conductor.selftest(agents=list(ready), raise_on_failure=False)
        except Exception as e:  # noqa: BLE001 - never ready without a selftest result
            log.error("rce selftest failed: %s", e, exc_info=True)
            outcome = {}
            error = f"{type(e).__name__}: {e}"
        else:
            error = "no selftest result"
        for agent, i in ready.items():
            unit = self._units[i]
            result = outcome.get(agent)
            selftest = ((result.body or {}).get("selftest") if result else None) or {}
            if result is None:
                results[i] = self._result(
                    unit, UNIT_FAILED, error, CONDUCTOR_ERROR, step="selftest"
                )
            elif not result.success:
                results[i] = self._failed(unit, "selftest", result)
            else:
                results[i] = self._result(
                    unit,
                    UNIT_READY,
                    selftest_frames=selftest.get("frames"),
                    selftest_fps=selftest.get("fps_measured"),
                )
        return results

    def _no_camera_result(self, unit: _Unit) -> UnitResult | None:
        """Failed result for an agent whose info lists no camera sensor, else None.

        The agent detects sensors from the kernel's camera devices at start, without
        opening the camera, so a missing or unregistered sensor shows here at no
        cost. Units on the ``fake`` backend have no sensor and are not checked.
        """
        ensemble = self._require_configured()
        agent_config = ensemble.agents.get(unit.agent)
        if (
            agent_config is not None
            and agent_config.camera_config.backend == CameraBackend.FAKE
        ):
            return None
        capabilities = (unit.info or {}).get("capabilities")
        if not isinstance(capabilities, dict):
            error = f"agent {unit.agent} did not report its camera models"
        elif not capabilities.get("camera_models"):
            error = (
                f"agent {unit.agent} reports no camera sensor; check the camera "
                "cable and that the kernel detects the sensor"
            )
        else:
            return None
        return self._result(unit, UNIT_FAILED, error, NO_CAMERA, step="camera_models")

    def _idle_result(self, unit: _Unit, status: Any) -> UnitResult:
        """Preflight result from an agent's acquisition status: ready only if idle.

        An agent without ``agent_state`` (older release) counts as busy while its
        acquisition is ``running``.
        """
        if not isinstance(status, dict) or "error" in status:
            error = status.get("error") if isinstance(status, dict) else None
            return self._result(
                unit,
                UNIT_FAILED,
                f"acquisition status not read: {error or 'no status'}",
                UNREACHABLE,
            )
        state = status.get("agent_state")
        if state is None:
            state = "running" if status.get("running") else "idle"
        if state == "idle":
            return self._result(unit, UNIT_READY)

        session = status.get("last_session") or {}
        uuid = session.get("acquisition_uuid") or status.get("acquisition_uuid")
        stale = (
            f"acquisition {session.get('acquisition_name') or '?'!r} "
            f"(uuid {uuid or '?'}, started {session.get('started') or '?'})"
        )
        if state == "failed":
            error = (
                f"agent {unit.agent} is failed: {stale} ended "
                f"{session.get('result') or 'abnormally'} and its process needs a "
                f"reset; {RESET_HINT}"
            )
            code = AGENT_FAILED
        else:
            error = (
                f"agent {unit.agent} is {state} with {stale}, left by another "
                f"session; {RESET_HINT}"
            )
            code = AGENT_BUSY
        more = {"stale_acquisition_uuid": str(uuid)} if uuid else {}
        return self._result(unit, UNIT_FAILED, error, code, agent_state=state, **more)

    def reset(self) -> list[UnitResult]:
        """End any acquisition on every agent, whatever its session; files are saved.

        For agents left recording by a killed host process. Each agent stops its
        acquisition first, so its files are saved, then returns to idle: the unit
        is ``ready``. Keeps the conductor connected, like ``preflight``.
        """
        self._require_configured()
        self._disconnect()
        try:
            conductor = self._connect()
            results = (
                conductor.reset(raise_on_failure=False) if conductor.agents else {}
            )
        except Exception as e:
            return self._all_failed(e, "reset")

        out = []
        for unit in self._units:
            result = results.get(unit.agent)
            if unit.excluded:
                out.append(self._excluded(unit))
            elif result is None:
                out.append(
                    self._result(unit, UNIT_FAILED, "no reset result", CONDUCTOR_ERROR)
                )
            elif result.success:
                out.append(self._result(unit, UNIT_READY))
            else:
                out.append(self._failed(unit, "reset", result))
        return out

    def start(self, target: CameraTarget) -> list[UnitResult]:
        """Initialise, preview and record on every reachable agent that did not fail
        the last preflight.

        A unit that failed preflight (the selftest included) is sent no start
        command and not waited on for a first frame; its start result is its
        preflight failure. The conductor fans each command out to the started
        agents, so an agent that failed an earlier step is still sent the later
        ones; its result stays the first failure. The stop still goes to every
        agent.
        """
        self._require_configured()
        self._target = target
        self._stop_results = None
        try:
            conductor = self._conductor or self._connect()
            failures: dict[str, tuple[str, AgentResult]] = {}
            started = [a for a in conductor.agents if a not in self._preflight_failed]
            if started:
                steps: list[tuple[str, Callable[[], Any]]] = [
                    (
                        "initialize_acquisition",
                        lambda: conductor.initialize_acquisition(
                            acquisition_path=target.host_relpath,
                            acquisition_name=target.host_name,
                            raise_on_failure=False,
                            agents=started,
                        ),
                    ),
                    (
                        "start_preview",
                        lambda: conductor.start_preview(
                            raise_on_failure=False, agents=started
                        ),
                    ),
                    (
                        "start_recording",
                        lambda: conductor.start_recording(
                            raise_on_failure=False, agents=started
                        ),
                    ),
                ]
                for step, command in steps:
                    results = command()
                    for agent in results.failed:
                        failures.setdefault(agent, (step, results[agent]))
                    if len(failures) >= len(started):
                        break
        except Exception as e:
            return self._all_failed(e, "start")

        if self._conductor is not None and getattr(self._conductor, "agents", None):
            skip = set(failures) | set(self._preflight_failed)
            for agent, result in self._wait_first_frames(skip).items():
                failures.setdefault(agent, ("first_frame", result))

        out = []
        for unit in self._units:
            if unit.excluded:
                out.append(self._excluded(unit))
            elif unit.agent in self._preflight_failed:
                out.append(self._preflight_failed[unit.agent])
            elif unit.agent in failures:
                step, result = failures[unit.agent]
                out.append(self._failed(unit, step, result))
            else:
                out.append(self._result(unit, UNIT_RECORDING, **self._session_extra()))
        return out

    def _frame_status(self) -> dict[str, dict[str, Any]]:
        """Frame count and camera error of each agent's acquisition; {} on failure."""
        try:
            raw = self._conductor.acquisition_status()
        except Exception as e:  # noqa: BLE001 - the check never ends a recording
            log.warning("rce: acquisition status not read: %s", e)
            return {}
        out: dict[str, dict[str, Any]] = {}
        for agent, status in (raw or {}).items():
            if not isinstance(status, dict) or "error" in status:
                continue
            info = status.get("debug_info") or {}
            out[agent] = {
                "frames": info.get("frames"),
                "camera_error": status.get("camera_error") or "",
            }
        return out

    def _wait_first_frames(self, skip: set[str]) -> dict[str, AgentResult]:
        """Failures for agents that record no frame within FIRST_FRAME_TIMEOUT_S.

        A camera that is open but delivers nothing (a CSI ribbon or sensor fault)
        accepts start_recording; only its frame count shows it.
        """
        waiting = {a for a in self._conductor.agents if a not in skip}
        status: dict[str, dict[str, Any]] = {}
        deadline = time.monotonic() + FIRST_FRAME_TIMEOUT_S
        while waiting:
            status = self._frame_status()
            if not status:
                return {}  # no status endpoint answer: leave the start as it was
            waiting = {a for a in waiting if not (status.get(a, {}).get("frames") or 0)}
            if not waiting or time.monotonic() >= deadline:
                break
            time.sleep(FRAME_POLL_S)
        return {
            agent: AgentResult(
                agent_name=agent,
                success=False,
                error=(
                    f"no frame recorded within {FIRST_FRAME_TIMEOUT_S:g} s"
                    + (
                        f": {status[agent]['camera_error']}"
                        if status.get(agent, {}).get("camera_error")
                        not in (None, "", "No error")
                        else ""
                    )
                ),
                error_code=NO_FRAMES,
            )
            for agent in waiting
        }

    def stop(self, reason: str) -> list[UnitResult]:
        """Stop every agent once; later calls return the first call's results."""
        if self._stop_results is not None:
            return self._stop_results
        log.info("rce stop: %s", reason)
        conductor = self._conductor
        if conductor is None or not conductor.stop_pending:
            # nothing was initialised, so there is nothing to stop or save
            return [
                self._excluded(unit)
                if unit.excluded
                else self._result(unit, UNIT_STOPPED)
                for unit in self._units
            ]
        before = self._frame_status()
        try:
            results = conductor.stop_acquisition(raise_on_failure=False)
        except Exception as e:
            self._stop_results = self._all_failed(e, "stop_acquisition")
            return self._stop_results
        results = _fail_frameless(results, before)

        out = []
        session = self._session_extra()
        for unit in self._units:
            result = results.get(unit.agent)
            if unit.excluded:
                out.append(self._excluded(unit))
            elif result is None:
                out.append(
                    self._result(
                        unit, UNIT_FAILED, "no stop result", CONDUCTOR_ERROR, **session
                    )
                )
            elif result.success:
                out.append(self._result(unit, UNIT_STOPPED, **session))
            else:
                out.append(self._failed(unit, "stop_acquisition", result))
        self._stop_results = out
        return out

    def close(self) -> None:
        """Stop the conductor (and any acquisition still running). Idempotent."""
        self._disconnect()

    # helpers

    def _session_extra(self) -> dict[str, Any]:
        ensemble = getattr(self._conductor, "ensemble_config", None)
        session = getattr(ensemble, "session", None)
        if session is None:
            return {}
        return {"acquisition_uuid": str(session.acquisition_uuid)}

    def _failed(self, unit: _Unit, step: str, result: AgentResult) -> UnitResult:
        return self._result(
            unit,
            UNIT_FAILED,
            result.error or "failed",
            _error_code(result),
            step=step,
            status_code=result.status_code,
            **self._session_extra(),
        )


def _fail_frameless(results: Any, before: dict[str, dict[str, Any]]) -> Any:
    """Mark a stopped agent failed whose camera recorded nothing or had stopped.

    The agent's stop succeeds for an open camera that delivered no frames, so the
    frame count and camera error read just before the stop decide.
    """
    for agent, status in before.items():
        result = results.get(agent)
        if result is None or not result.success:
            continue
        frames = status.get("frames")
        error = status.get("camera_error") or ""
        if frames == 0 or "no new frames" in error:
            results[agent] = AgentResult(
                agent_name=agent,
                success=False,
                status_code=result.status_code,
                error=(
                    f"camera recorded {frames} frames"
                    + (f": {error}" if error and error != "No error" else "")
                ),
                error_code=NO_FRAMES,
            )
    return results
