"""Conductor heartbeat, per-call timeouts, agent URL and session handling."""

import pytest

pytest.importorskip("aiohttp")

import asyncio
import contextlib
import socket
import threading
import time

from aiohttp import web

import rpi_camera_ensemble.conductor.conductor as conductor_module
from rpi_camera_ensemble.acquisition.process.manager import (
    COMMAND_TIMEOUT_S,
    DESTROY_TIMEOUT_S,
    INIT_TIMEOUT_S,
    KILL_JOIN_S,
    STOP_TIMEOUT_S,
)
from rpi_camera_ensemble.conductor.agent_client import AgentClient, agent_base_url
from rpi_camera_ensemble.conductor.conductor import Conductor
from rpi_camera_ensemble.conductor.models import (
    INCOMPATIBLE_AGENT,
    UNAUTHORIZED,
    UNREACHABLE,
    WRONG_AGENT,
    AgentConnection,
    AgentResult,
    EnsembleError,
)
from rpi_camera_ensemble.config.acquisition import EnsembleAcquisitionConfig
from rpi_camera_ensemble.config.conductor import ConductorConfig

# ---------------------------------------------------------------------------
# Agent URL


@pytest.mark.parametrize(
    "address",
    [
        "http://192.0.2.11:8876",
        "http://192.0.2.11:8876/",
        "http://192.0.2.11:8876/api/v1",
        "http://192.0.2.11:8876//api/v1",
        "192.0.2.11:8876",
        "192.0.2.11:8876//api/v1",
    ],
)
def test_agent_base_url_owns_the_api_prefix(address):
    assert agent_base_url(address) == "http://192.0.2.11:8876/api/v1"


def test_agent_base_url_keeps_https_and_path():
    assert agent_base_url("https://cam01.example:443") == (
        "https://cam01.example:443/api/v1"
    )
    assert agent_base_url("https://example.org/rig//cam01/api/v1/") == (
        "https://example.org/rig/cam01/api/v1"
    )


# ---------------------------------------------------------------------------
# Timeouts


def test_default_timeouts_exceed_the_agent_budgets():
    cfg = ConductorConfig()
    assert cfg.request_timeout > COMMAND_TIMEOUT_S
    # A failed init or a stop waits for its reply, then tears the process down
    teardown = DESTROY_TIMEOUT_S + 2 * KILL_JOIN_S
    assert cfg.init_timeout > INIT_TIMEOUT_S + teardown
    assert cfg.stop_timeout > STOP_TIMEOUT_S + teardown


# ---------------------------------------------------------------------------
# Fake agent served in a background thread


class _FakeAgent:
    """Minimal agent API; records the requests it sees."""

    def __init__(
        self,
        status: int = 200,
        info: dict | None = None,
        token: str | None = None,
        delay: float = 0.0,
    ):
        self.status = status
        self.delay = delay  # seconds before every answer
        # /agent/config answers 401 unless the request carries this token
        self.token = token
        self.auth_headers: list[str | None] = []
        # None answers /agent/info with 404, like agents before the endpoint
        self.info = (
            {"rce_version": "x", "api_schema_version": 1, "instance_name": "cam01"}
            if info is None
            else info
        )
        self.requests: list[tuple[str, str]] = []
        self._loop = asyncio.new_event_loop()
        self._runner: web.AppRunner | None = None
        with contextlib.closing(socket.socket()) as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)

    async def _handle(self, request: web.Request) -> web.Response:
        self.requests.append((request.path, request.query_string))
        await asyncio.sleep(self.delay)
        if request.path == "/api/v1/agent/logs":
            return web.json_response({"lines": []})
        if request.path == "/api/v1/agent/info" and self.info:
            return web.json_response(self.info)
        if request.path == "/api/v1/agent/config":
            given = request.headers.get("Authorization")
            self.auth_headers.append(given)
            if self.token and given != f"Bearer {self.token}":
                return web.json_response({"detail": "invalid token"}, status=401)
            return web.json_response({"instance_name": "cam01"})
        if request.path != "/api/v1/agent/status":
            return web.json_response({"detail": "Not Found"}, status=404)
        return web.json_response({"instance_name": "cam01"}, status=self.status)

    async def _start(self) -> None:
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self._handle)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        await web.TCPSite(self._runner, "127.0.0.1", self.port).start()

    def __enter__(self) -> "_FakeAgent":
        self._thread.start()
        asyncio.run_coroutine_threadsafe(self._start(), self._loop).result(5)
        return self

    def __exit__(self, *exc) -> None:
        assert self._runner is not None
        asyncio.run_coroutine_threadsafe(self._runner.cleanup(), self._loop).result(5)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(5)

    def status_calls(self) -> int:
        return sum(1 for path, _ in self.requests if path.endswith("/agent/status"))


def _client_call(address: str, method: str, **kwargs):
    async def call():
        async with AgentClient(AgentConnection(name="cam01", address=address)) as c:
            return await getattr(c, method)(**kwargs)

    return asyncio.run(call())


@pytest.mark.parametrize("suffix", ["", "//api/v1", "/api/v1"])
def test_is_online_with_any_url_form(suffix):
    with _FakeAgent() as agent:
        address = f"http://127.0.0.1:{agent.port}{suffix}"
        assert _client_call(address, "is_online") is True
        assert agent.requests == [("/api/v1/agent/status", "")]


def test_is_online_false_on_http_error():
    with _FakeAgent(status=404) as agent:
        assert _client_call(f"127.0.0.1:{agent.port}", "is_online") is False


def test_get_agent_logs_sends_limit():
    with _FakeAgent() as agent:
        _client_call(f"127.0.0.1:{agent.port}", "get_agent_logs", limit=7)
        assert agent.requests == [("/api/v1/agent/logs", "limit=7")]


# ---------------------------------------------------------------------------
# Conductor


def _ensemble(*urls: str, **entry) -> EnsembleAcquisitionConfig:
    return EnsembleAcquisitionConfig.model_validate(
        {
            "agents": {
                f"cam0{i + 1}": {"api_url": url, "camera_config": {}, **entry}
                for i, url in enumerate(urls)
            }
        }
    )


@pytest.fixture
def make_conductor(tmp_path):
    made: list[Conductor] = []

    def make(ensemble, **cfg) -> Conductor:
        c = Conductor(ConductorConfig(log_dir=tmp_path, **cfg), ensemble)
        c.start()
        made.append(c)
        return c

    yield make
    for c in made:
        c.agents = {}
        c.stop()


def test_setup_agents_starts_a_heartbeat_per_agent(make_conductor):
    with _FakeAgent() as agent:
        conductor = make_conductor(
            _ensemble(f"http://127.0.0.1:{agent.port}//api/v1"),
            heartbeat_interval=0.1,
        )
        conductor.setup_agents()
        assert set(conductor._heartbeat_tasks) == {"cam01"}
        deadline = time.monotonic() + 5
        while agent.status_calls() < 3 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert agent.status_calls() >= 3
        assert conductor.agents["cam01"].connection.last_heartbeat is not None


def test_setup_agents_without_heartbeat(make_conductor):
    with _FakeAgent() as agent:
        conductor = make_conductor(
            _ensemble(f"http://127.0.0.1:{agent.port}"), enable_heartbeat=False
        )
        conductor.setup_agents()
        assert conductor._heartbeat_tasks == {}


def test_setup_agents_reads_agent_info(make_conductor):
    with _FakeAgent() as agent:
        conductor = make_conductor(
            _ensemble(f"127.0.0.1:{agent.port}", instance_name="cam01"),
            enable_heartbeat=False,
        )
        results = conductor.setup_agents()
        assert results.ok
        assert results["cam01"].body["instance_name"] == "cam01"
        assert conductor.agents["cam01"].connection.info["api_schema_version"] == 1
        # a second call keeps the agent and reports it again
        assert conductor.setup_agents().ok


@pytest.mark.parametrize(
    "info, entry, code, words",
    [
        (
            {"api_schema_version": 2, "instance_name": "cam01", "rce_version": "9"},
            {},
            INCOMPATIBLE_AGENT,
            "API schema version 2",
        ),
        ({}, {}, INCOMPATIBLE_AGENT, "has no /agent/info"),
        (
            {"api_schema_version": 1, "instance_name": "cam09", "rce_version": "x"},
            {"instance_name": "cam01"},
            WRONG_AGENT,
            "'cam09'",
        ),
    ],
)
def test_setup_agents_refuses_incompatible_agent(
    make_conductor, info, entry, code, words
):
    with _FakeAgent(info=info) as bad, _FakeAgent() as good:
        conductor = make_conductor(
            _ensemble(f"127.0.0.1:{bad.port}", f"127.0.0.1:{good.port}", **entry),
            enable_heartbeat=False,
        )
        with pytest.raises(EnsembleError, match="setup_agents failed on 1/2") as exc:
            conductor.setup_agents()
        result = exc.value.results["cam01"]
        assert result.error_code == code
        assert words in result.error
        # the refused agent is left out, the other one is set up
        assert set(conductor.agents) == {"cam02"}


def test_setup_agents_unreachable_without_raising(make_conductor):
    with _FakeAgent(status=503) as agent:
        conductor = make_conductor(
            _ensemble(f"127.0.0.1:{agent.port}"), enable_heartbeat=False
        )
        results = conductor.setup_agents(raise_on_failure=False)
        assert results.failed == ["cam01"]
        assert results["cam01"].error_code == UNREACHABLE
        assert results["cam01"].status_code == 503
        assert conductor.agents == {}


def test_setup_agents_bounds_a_slow_agent(make_conductor, monkeypatch):
    # every request answers within request_timeout, the whole check does not
    monkeypatch.setattr(conductor_module, "_SETUP_CHECK_REQUESTS", 1)
    monkeypatch.setattr(conductor_module, "_SETUP_CHECK_MARGIN_S", 0.1)
    with _FakeAgent(delay=0.6) as slow, _FakeAgent() as good:
        conductor = make_conductor(
            _ensemble(f"127.0.0.1:{slow.port}", f"127.0.0.1:{good.port}"),
            enable_heartbeat=False,
            request_timeout=1.0,
        )
        with pytest.raises(EnsembleError, match="setup_agents failed on 1/2") as exc:
            conductor.setup_agents()
        result = exc.value.results["cam01"]
        assert result.error_code == UNREACHABLE
        assert "within 1.1 s" in result.error
        assert set(conductor.agents) == {"cam02"}


def test_setup_agents_sends_the_ensemble_token(make_conductor, monkeypatch):
    monkeypatch.setenv("RCE_API_TOKEN", "env-token")
    with _FakeAgent(token="example-token") as agent:
        ensemble = _ensemble(f"127.0.0.1:{agent.port}")
        ensemble.api_token = "example-token"
        conductor = make_conductor(ensemble, enable_heartbeat=False)
        assert conductor.setup_agents().ok
        assert agent.auth_headers == ["Bearer example-token"]


def test_setup_agents_falls_back_to_the_env_token(make_conductor, monkeypatch):
    monkeypatch.setenv("RCE_API_TOKEN", "example-token")
    with _FakeAgent(token="example-token") as agent:
        conductor = make_conductor(
            _ensemble(f"127.0.0.1:{agent.port}"), enable_heartbeat=False
        )
        assert conductor.setup_agents().ok


def test_setup_agents_refuses_a_wrong_token(make_conductor, monkeypatch):
    monkeypatch.delenv("RCE_API_TOKEN", raising=False)
    with _FakeAgent(token="example-token") as agent:
        conductor = make_conductor(
            _ensemble(f"127.0.0.1:{agent.port}"), enable_heartbeat=False
        )
        results = conductor.setup_agents(raise_on_failure=False)
        assert results["cam01"].error_code == UNAUTHORIZED
        assert "RCE_API_TOKEN" in results["cam01"].error
        assert conductor.agents == {}


class _SlowAgent:
    def __init__(self, name: str, delay: float):
        self.connection = AgentConnection(name=name, address="192.0.2.11:8876")
        self.delay = delay
        self.requests: list[dict] = []
        self.stops: list = []

    def _ok(self) -> AgentResult:
        return AgentResult(agent_name=self.connection.name, success=True)

    async def initialize_acquisition(self, acquisition_request):
        self.requests.append(acquisition_request)
        return self._ok()

    async def start_preview(self):
        await asyncio.sleep(self.delay)
        return self._ok()

    async def start_recording(self):
        return self._ok()

    async def stop(self, acquisition_uuid=None):
        self.stops.append(acquisition_uuid)
        await asyncio.sleep(self.delay)
        return self._ok()


def test_each_call_waits_for_its_own_timeout(make_conductor, monkeypatch):
    monkeypatch.setattr(conductor_module, "_FAN_OUT_MARGIN_S", 0.0)
    conductor = make_conductor(
        _ensemble("http://192.0.2.11:8876"), request_timeout=0.3, stop_timeout=3.0
    )
    conductor.agents = {"cam01": _SlowAgent("cam01", delay=0.8)}  # type: ignore[dict-item]
    assert conductor.stop_acquisition().succeeded == ["cam01"]
    with pytest.raises(TimeoutError):
        conductor.start_preview()


def _session_uuid(agent: _SlowAgent, i: int = -1) -> str:
    return str(agent.requests[i]["session"]["acquisition_uuid"])


def test_initialize_acquisition_keeps_the_open_session(make_conductor):
    conductor = make_conductor(_ensemble("http://192.0.2.11:8876"))
    agent = _SlowAgent("cam01", delay=0.0)
    conductor.agents = {"cam01": agent}  # type: ignore[dict-item]

    conductor.initialize_acquisition("rce_test", "sess")
    conductor.initialize_acquisition("rce_test", "sess")  # retry
    assert _session_uuid(agent, 0) == _session_uuid(agent, 1)

    conductor.initialize_acquisition("rce_test", "other")
    assert _session_uuid(agent, 2) != _session_uuid(agent, 1)

    conductor.stop_acquisition()
    conductor.initialize_acquisition("rce_test", "other")
    assert _session_uuid(agent, 3) != _session_uuid(agent, 2)


def test_initialize_acquisition_uses_a_preset_session(make_conductor):
    ensemble = _ensemble("http://192.0.2.11:8876")
    ensemble.initialize_session(acquisition_path="rce_test", acquisition_name="sess")
    assert ensemble.session is not None
    preset = str(ensemble.session.acquisition_uuid)
    conductor = make_conductor(ensemble)
    agent = _SlowAgent("cam01", delay=0.0)
    conductor.agents = {"cam01": agent}  # type: ignore[dict-item]
    conductor.initialize_acquisition("rce_test", "sess")
    assert _session_uuid(agent) == preset


def test_initialize_acquisition_reuses_only_an_init_only_session(make_conductor):
    conductor = make_conductor(_ensemble("http://192.0.2.11:8876"))
    agent = _SlowAgent("cam01", delay=0.0)
    conductor.agents = {"cam01": agent}  # type: ignore[dict-item]

    conductor.initialize_acquisition("rce_test", "sess")
    conductor.start_preview()
    conductor.initialize_acquisition("rce_test", "sess")
    assert _session_uuid(agent, 1) == _session_uuid(agent, 0)

    conductor.start_recording()
    conductor.initialize_acquisition("rce_test", "sess")
    assert _session_uuid(agent, 2) != _session_uuid(agent, 1)


def test_failed_stop_still_ends_the_session(make_conductor):
    conductor = make_conductor(_ensemble("http://192.0.2.11:8876"))
    agent = _SlowAgent("cam01", delay=0.0)

    async def failing_stop(acquisition_uuid=None):
        return AgentResult(agent_name="cam01", success=False, error="busy")

    agent.stop = failing_stop  # type: ignore[method-assign]
    conductor.agents = {"cam01": agent}  # type: ignore[dict-item]

    conductor.initialize_acquisition("rce_test", "sess")
    with pytest.raises(EnsembleError):
        conductor.stop_acquisition()
    conductor.initialize_acquisition("rce_test", "sess")
    assert _session_uuid(agent, 1) != _session_uuid(agent, 0)


def _wait_for(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.05)
    return predicate()


def test_recording_limit_counts_from_record_start(make_conductor):
    conductor = make_conductor(
        _ensemble("http://192.0.2.11:8876"),
        max_recording_duration_sec=1,
        heartbeat_interval=0.1,
    )
    agent = _SlowAgent("cam01", delay=0.0)
    conductor.agents = {"cam01": agent}  # type: ignore[dict-item]

    conductor.initialize_acquisition("rce_test", "sess")
    conductor.start_preview()
    time.sleep(1.3)  # preview past the limit does not count
    assert agent.stops == []

    started = time.monotonic()
    conductor.start_recording()
    assert _wait_for(lambda: len(agent.stops) == 1)
    assert time.monotonic() - started >= 1.0
    assert str(agent.stops[0]) == _session_uuid(agent)


def test_each_recording_gets_its_own_limit(make_conductor):
    conductor = make_conductor(
        _ensemble("http://192.0.2.11:8876"),
        max_recording_duration_sec=1,
        heartbeat_interval=0.1,
    )
    agent = _SlowAgent("cam01", delay=0.0)
    conductor.agents = {"cam01": agent}  # type: ignore[dict-item]

    conductor.initialize_acquisition("rce_test", "first")
    conductor.start_recording()
    assert _wait_for(lambda: len(agent.stops) == 1)
    first = _session_uuid(agent)

    conductor.initialize_acquisition("rce_test", "first")
    second = _session_uuid(agent)
    assert second != first
    started = time.monotonic()
    conductor.start_recording()
    assert _wait_for(lambda: len(agent.stops) == 2)
    assert time.monotonic() - started >= 1.0
    assert str(agent.stops[1]) == second
