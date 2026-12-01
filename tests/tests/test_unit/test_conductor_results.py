"""AgentClient reads the agent's reply; the Conductor reports per-agent failures."""

import pytest

pytest.importorskip("aiohttp")

import asyncio
from uuid import uuid4

from aiohttp import web

from rpi_camera_ensemble.conductor.agent_client import AgentClient
from rpi_camera_ensemble.conductor.conductor import Conductor
from rpi_camera_ensemble.conductor.models import (
    AgentConnection,
    AgentResult,
    EnsembleError,
)
from rpi_camera_ensemble.config.acquisition import EnsembleAcquisitionConfig
from rpi_camera_ensemble.config.conductor import ConductorConfig

# ---------------------------------------------------------------------------
# AgentClient against a fake agent


def _fake_agent_app(status: int, body) -> web.Application:
    async def handler(request: web.Request) -> web.Response:
        if isinstance(body, str):
            return web.Response(status=status, text=body)
        return web.json_response(body, status=status)

    app = web.Application()
    app.router.add_route("POST", "/{tail:.*}", handler)
    return app


async def _call_fake_agent(status: int, body, method: str, **kwargs) -> AgentResult:
    runner = web.AppRunner(_fake_agent_app(status, body))
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    try:
        async with AgentClient(
            AgentConnection(name="cam01", address=f"127.0.0.1:{port}")
        ) as client:
            return await getattr(client, method)(**kwargs)
    finally:
        await runner.cleanup()


@pytest.mark.parametrize(
    ("status", "body", "success", "error"),
    [
        (200, {"success": True, "error": None}, True, None),
        # agents before the status codes answered failures with 200
        (200, {"success": False, "error": "no camera"}, False, "no camera"),
        (503, {"success": False, "error": "no camera"}, False, "no camera"),
        (507, {"success": False, "error": "disk"}, False, "disk"),
        (404, {"detail": "Not Found"}, False, "Not Found"),
        (500, "Internal Server Error", False, "HTTP 500"),
    ],
)
@pytest.mark.parametrize("method", ["start_preview", "start_recording"])
def test_client_command_result(status, body, success, error, method):
    result = asyncio.run(_call_fake_agent(status, body, method))
    assert result.agent_name == "cam01"
    assert result.success is success
    assert bool(result) is success
    assert result.status_code == status
    assert result.error == error


def test_client_stop_409():
    body = {"success": False, "error": "acquisition_uuid mismatch"}
    result = asyncio.run(_call_fake_agent(409, body, "stop", acquisition_uuid=uuid4()))
    assert not result.success
    assert result.status_code == 409
    assert result.body == body


def test_client_connection_error_is_a_failed_result():
    async def call() -> AgentResult:
        async with AgentClient(
            AgentConnection(name="cam01", address="127.0.0.1:9")
        ) as client:
            return await client.initialize_acquisition({})

    result = asyncio.run(call())
    assert not result.success
    assert result.status_code is None
    assert result.error


# ---------------------------------------------------------------------------
# Conductor over stub agent clients


class _StubAgent:
    def __init__(self, name: str, success: bool = True, raises: bool = False):
        self.connection = AgentConnection(name=name, address="192.0.2.1:8876")
        self.success = success
        self.raises = raises
        self.calls: list[str] = []

    async def _result(self, call: str) -> AgentResult:
        self.calls.append(call)
        if self.raises:
            raise TimeoutError("agent did not answer")
        return AgentResult(
            agent_name=self.connection.name,
            success=self.success,
            status_code=200 if self.success else 503,
            error=None if self.success else "no camera",
        )

    async def initialize_acquisition(self, acquisition_request):
        return await self._result("init")

    async def start_preview(self):
        return await self._result("preview")

    async def start_recording(self):
        return await self._result("record")

    async def stop(self, acquisition_uuid=None):
        return await self._result("stop")

    async def reset(self):
        return await self._result("reset")


@pytest.fixture
def conductor(tmp_path):
    ensemble = EnsembleAcquisitionConfig.model_validate(
        {
            "agents": {
                name: {"api_url": "http://192.0.2.1:8876", "camera_config": {}}
                for name in ("cam01", "cam02", "cam03")
            }
        }
    )
    c = Conductor(ConductorConfig(log_dir=tmp_path), ensemble)
    c.start()
    yield c
    if c._loop is not None and c._loop.is_running():
        c.agents = {}
        c.stop()


def _use(conductor, *agents):
    conductor.agents = {a.connection.name: a for a in agents}


@pytest.mark.parametrize(
    "method", ["start_preview", "start_recording", "stop_acquisition", "reset"]
)
def test_conductor_command_all_ok(conductor, method):
    _use(conductor, _StubAgent("cam01"), _StubAgent("cam02"))
    results = getattr(conductor, method)()
    assert results.ok
    assert results.failed == []
    assert set(results) == {"cam01", "cam02"}
    assert all(isinstance(r, AgentResult) for r in results.values())


@pytest.mark.parametrize(
    "method", ["start_preview", "start_recording", "stop_acquisition", "reset"]
)
def test_conductor_command_raises_naming_failed_agents(conductor, method):
    _use(
        conductor,
        _StubAgent("cam01"),
        _StubAgent("cam02", success=False),
        _StubAgent("cam03", raises=True),
    )
    with pytest.raises(EnsembleError) as excinfo:
        getattr(conductor, method)()
    err = excinfo.value
    assert err.failed == ["cam02", "cam03"]
    assert err.results["cam01"].success
    assert err.results["cam02"].error == "no camera"
    assert "TimeoutError" in err.results["cam03"].error
    assert "cam02" in str(err) and "cam03" in str(err)


def test_conductor_command_without_raising_returns_failed_agents(conductor):
    _use(conductor, _StubAgent("cam01"), _StubAgent("cam02", success=False))
    results = conductor.start_recording(raise_on_failure=False)
    assert not results.ok
    assert results.failed == ["cam02"]
    assert results.succeeded == ["cam01"]


def test_start_commands_on_a_subset_leave_the_others_alone(conductor):
    a, b, c = _StubAgent("cam01"), _StubAgent("cam02"), _StubAgent("cam03")
    _use(conductor, a, b, c)
    subset = ["cam01", "cam03"]
    for results in (
        conductor.initialize_acquisition("rce_test", "sess", agents=subset),
        conductor.start_preview(agents=subset),
        conductor.start_recording(agents=subset),
    ):
        assert list(results) == subset
    assert a.calls == c.calls == ["init", "preview", "record"]
    assert b.calls == []
    conductor.stop_acquisition()
    assert b.calls == ["stop"]


def test_initialize_acquisition_raises_on_failure(conductor):
    _use(conductor, _StubAgent("cam01"), _StubAgent("cam02", success=False))
    with pytest.raises(EnsembleError) as excinfo:
        conductor.initialize_acquisition("rce_test", "sess")
    assert excinfo.value.failed == ["cam02"]

    results = conductor.initialize_acquisition(
        "rce_test", "sess", raise_on_failure=False
    )
    assert results.failed == ["cam02"]


def test_conductor_stop_does_not_raise_on_agent_failure(conductor):
    agent = _StubAgent("cam01", success=False)
    _use(conductor, agent)
    conductor.initialize_acquisition("rce_test", "sess", raise_on_failure=False)
    conductor.stop()
    assert agent.calls == ["init", "stop"]


def test_conductor_stop_does_not_stop_a_stopped_session(conductor):
    agent = _StubAgent("cam01")
    _use(conductor, agent)
    assert not conductor.stop_pending  # nothing initialized: nothing to stop
    conductor.initialize_acquisition("rce_test", "sess")
    assert conductor.stop_pending
    conductor.stop_acquisition()
    assert not conductor.stop_pending
    conductor.stop()
    assert agent.calls == ["init", "stop"]


def test_reset_ends_the_session_and_stop_closes_the_loop(conductor):
    agent = _StubAgent("cam01")
    _use(conductor, agent)
    conductor.initialize_acquisition("rce_test", "sess")
    assert conductor.reset(raise_on_failure=False).ok
    assert not conductor.stop_pending
    loop = conductor._loop
    conductor.stop()
    assert agent.calls == ["init", "reset"]
    assert loop.is_closed() and conductor._loop is None
    conductor.stop()  # idempotent


def test_cli_run_stops_once(conductor, monkeypatch, tmp_path):
    from types import SimpleNamespace

    import rpi_camera_ensemble.cli.conductor.entrypoint as entrypoint
    import rpi_camera_ensemble.config.acquisition as acquisition_config

    agent = _StubAgent("cam01")

    def setup_agents():
        _use(conductor, agent)

    monkeypatch.setattr(conductor, "setup_agents", setup_agents)
    monkeypatch.setattr(conductor, "start", lambda: None)
    monkeypatch.setattr(entrypoint, "Conductor", lambda **kwargs: conductor)
    monkeypatch.setattr(entrypoint.signal, "signal", lambda sig, handler: None)
    monkeypatch.setattr(
        acquisition_config.EnsembleAcquisitionConfig,
        "from_yaml",
        classmethod(lambda cls, path: conductor.ensemble_config),
    )
    args = SimpleNamespace(
        config="ensemble.yaml",
        log_dir=str(tmp_path),
        log_level="info",
        acquisition_path="rce_test",
        acquisition_name="sess",
        no_preview=False,
        duration=0.01,
    )
    assert entrypoint._run(args) == 0
    assert agent.calls == ["init", "preview", "record", "stop"]


# ---------------------------------------------------------------------------
# Selftest across agents


class _SelftestAgent(_StubAgent):
    def __init__(
        self, name, success=True, raises=False, features=("acquisition_selftest",)
    ):
        super().__init__(name, success=success, raises=raises)
        self.connection.info = {"capabilities": {"features": list(features)}}
        self.requests: list[dict] = []

    async def selftest(self, selftest_request, timeout):
        self.requests.append(selftest_request)
        result = await self._result("selftest")
        result.body = {
            "success": self.success,
            "selftest": {"ok": self.success, "frames": 5, "frames_requested": 5},
        }
        return result


def test_selftest_aggregates_per_agent_results(conductor):
    ok, broken, old = (
        _SelftestAgent("cam01"),
        _SelftestAgent("cam02", success=False),
        _SelftestAgent("cam03", features=()),
    )
    _use(conductor, ok, broken, old)

    results = conductor.selftest(frames=5, timeout_s=1.0, raise_on_failure=False)

    assert list(results) == ["cam01", "cam02", "cam03"]
    assert results.succeeded == ["cam01"]
    assert results["cam02"].error == "no camera"
    assert results["cam03"].error_code == "selftest_unsupported"
    assert old.calls == []  # never sent to an agent without the verb
    request = ok.requests[0]
    assert request["frames"] == 5 and request["timeout_s"] == 1.0
    assert request["camera_config"]["backend"] == "picamera2"

    with pytest.raises(EnsembleError) as excinfo:
        conductor.selftest()
    assert excinfo.value.failed == ["cam02", "cam03"]


def test_selftest_on_a_subset_and_an_exception_fails_that_agent(conductor):
    ok, raising = _SelftestAgent("cam01"), _SelftestAgent("cam02", raises=True)
    _use(conductor, ok, raising, _SelftestAgent("cam03"))

    results = conductor.selftest(agents=["cam01", "cam02"], raise_on_failure=False)

    assert list(results) == ["cam01", "cam02"]
    assert results["cam01"].success
    assert "TimeoutError" in results["cam02"].error


def test_selftest_rejects_out_of_range_values_before_any_request(conductor):
    agent = _SelftestAgent("cam01")
    _use(conductor, agent)
    with pytest.raises(ValueError):
        conductor.selftest(frames=1)
    assert agent.calls == []


def test_client_selftest_reads_the_result():
    body = {"success": False, "error_code": "no_frames", "selftest": {"ok": False}}
    result = asyncio.run(
        _call_fake_agent(503, body, "selftest", selftest_request={}, timeout=5.0)
    )
    assert not result.success
    assert result.error_code == "no_frames"
    assert result.body["selftest"] == {"ok": False}


def test_cli_selftest_reports_each_agent(conductor, monkeypatch, capsys):
    from types import SimpleNamespace

    import rpi_camera_ensemble.cli.conductor.entrypoint as entrypoint
    import rpi_camera_ensemble.config.acquisition as acquisition_config

    agents = [_SelftestAgent("cam01"), _SelftestAgent("cam02", success=False)]

    def setup_agents(raise_on_failure=True):
        _use(conductor, *agents)
        from rpi_camera_ensemble.conductor.models import EnsembleResult

        return EnsembleResult(
            (a.connection.name, AgentResult(agent_name=a.connection.name, success=True))
            for a in agents
        )

    monkeypatch.setattr(conductor, "setup_agents", setup_agents)
    monkeypatch.setattr(conductor, "start", lambda: None)
    monkeypatch.setattr(entrypoint, "Conductor", lambda **kwargs: conductor)
    monkeypatch.setattr(
        acquisition_config.EnsembleAcquisitionConfig,
        "from_yaml",
        classmethod(lambda cls, path: conductor.ensemble_config),
    )
    args = SimpleNamespace(
        config="ensemble.yaml", log_dir=None, log_level="info", frames=5, timeout=1.0
    )
    assert entrypoint._selftest(args) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "cam01: ok (5/5 frames)"
    assert out[1].startswith("cam02: FAILED") and "no camera" in out[1]
