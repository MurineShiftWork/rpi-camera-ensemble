import pytest

pytest.importorskip("fastapi")  # skip entire module if agent extra not installed

from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

import rpi_camera_ensemble.agent.agent as agent_module
from rpi_camera_ensemble.acquisition.process.models import (
    ACQUISITION_FAILED,
    INSUFFICIENT_STORAGE,
    INVALID_REQUEST,
    UUID_MISMATCH,
    WRONG_STATE,
)
from rpi_camera_ensemble.agent.agent import Agent
from rpi_camera_ensemble.agent.agent_api_interface import (
    AcquisitionRequestError,
    AgentAPIInterface,
    failure_status_code,
)
from rpi_camera_ensemble.agent.api.factory import create_api
from rpi_camera_ensemble.config.acquisition import (
    AcquisitionConfigsResponse,
    AcquisitionStatusResponse,
    AgentAcquisitionRequest,
)
from rpi_camera_ensemble.config.agent import AgentConfig
from rpi_camera_ensemble.config.api_models import (
    AcquisitionInitResponse,
    AcquisitionStartPreviewResponse,
    AcquisitionStartRecordResponse,
    AcquisitionStopResponse,
    AgentCapabilities,
    AgentInfoResponse,
    AgentStatusResponse,
    DiskUsageResponse,
)

API_PREFIX = "/api/v1"


class _StubInterface:
    """Minimal stub for AgentAPIInterface - no Agent process needed."""

    @property
    def agent_info(self) -> AgentInfoResponse:
        return AgentInfoResponse(
            rce_version="1.2.3",
            api_schema_version=1,
            instance_name="test-rpi",
            capabilities=AgentCapabilities(
                gpio_libraries=["lgpio"], camera_models=["imx219"]
            ),
        )

    @property
    def agent_status(self) -> AgentStatusResponse:
        return AgentStatusResponse(
            instance_name="test-rpi",
            uptime=timedelta(seconds=42),
            disk_usage=DiskUsageResponse(total_gb=100.0, used_gb=20.0, free_gb=80.0),
            status={"heartbeat": True, "camera": False},
        )

    @property
    def agent_config(self) -> AgentConfig:
        return AgentConfig(instance_name="test-rpi", api_port=8876)

    def agent_logs(self, limit=None) -> dict:
        return {"lines": ["boot", "ready"]}

    @property
    def acquisition_status(self) -> AcquisitionStatusResponse:
        return AcquisitionStatusResponse(running=False)

    @property
    def acquisition_uuid(self) -> str:
        return str(uuid4())

    @property
    def acquisition_configs(self) -> AcquisitionConfigsResponse:
        return AcquisitionConfigsResponse(running=False)

    def acquisition_init(self, acquisition_request) -> AcquisitionInitResponse:
        return AcquisitionInitResponse(success=True)

    def acquisition_start_preview(self) -> AcquisitionStartPreviewResponse:
        return AcquisitionStartPreviewResponse(success=True)

    def acquisition_start_record(self) -> AcquisitionStartRecordResponse:
        return AcquisitionStartRecordResponse(success=True)

    def acquisition_stop(self, acquisition_uuid) -> AcquisitionStopResponse:
        return AcquisitionStopResponse(success=True)


class _ErrorStubInterface(_StubInterface):
    """Raises RuntimeError for routes that propagate it as 503."""

    @property
    def acquisition_status(self) -> AcquisitionStatusResponse:
        raise RuntimeError("process not responding")

    def agent_logs(self, limit=None) -> dict:
        raise RuntimeError("log file unavailable")


def _make_client(stub) -> TestClient:
    app = create_api()
    app.state.agent_interface = stub
    return TestClient(app)


@pytest.fixture(scope="module")
def client():
    return _make_client(_StubInterface())


@pytest.fixture(scope="module")
def error_client():
    return _make_client(_ErrorStubInterface())


# ---------------------------------------------------------------------------
# Agent routes
# ---------------------------------------------------------------------------


def test_get_agent_status_ok(client):
    r = client.get(f"{API_PREFIX}/agent/status")
    assert r.status_code == 200
    data = r.json()
    assert data["instance_name"] == "test-rpi"
    assert "uptime" in data
    assert data["disk_usage"]["free_gb"] == 80.0
    assert data["status"]["heartbeat"] is True


def test_get_agent_info_ok(client):
    r = client.get(f"{API_PREFIX}/agent/info")
    assert r.status_code == 200
    data = r.json()
    assert data["rce_version"] == "1.2.3"
    assert data["api_schema_version"] == 1
    assert data["instance_name"] == "test-rpi"
    assert data["capabilities"]["gpio_libraries"] == ["lgpio"]
    assert data["capabilities"]["camera_models"] == ["imx219"]


def test_get_agent_config_ok(client):
    r = client.get(f"{API_PREFIX}/agent/config")
    assert r.status_code == 200
    data = r.json()
    assert data["instance_name"] == "test-rpi"
    assert data["api_port"] == 8876


def test_get_agent_logs_ok(client):
    r = client.get(f"{API_PREFIX}/agent/logs")
    assert r.status_code == 200
    assert "lines" in r.json()


def test_get_agent_logs_with_limit(client):
    r = client.get(f"{API_PREFIX}/agent/logs?limit=5")
    assert r.status_code == 200


def test_get_agent_logs_error_returns_503(error_client):
    r = error_client.get(f"{API_PREFIX}/agent/logs")
    assert r.status_code == 503


# ---------------------------------------------------------------------------
# Acquisition status / info routes
# ---------------------------------------------------------------------------


def test_get_acquisition_status_ok(client):
    r = client.get(f"{API_PREFIX}/agent/acquisition/status")
    assert r.status_code == 200
    assert r.json()["running"] is False


def test_get_acquisition_status_error_returns_503(error_client):
    r = error_client.get(f"{API_PREFIX}/agent/acquisition/status")
    assert r.status_code == 503


def test_get_acquisition_uuid_ok(client):
    r = client.get(f"{API_PREFIX}/agent/acquisition/uuid")
    assert r.status_code == 200
    UUID(r.json())  # raises ValueError if not a valid UUID


def test_get_acquisition_config_ok(client):
    r = client.get(f"{API_PREFIX}/agent/acquisition/config")
    assert r.status_code == 200
    assert r.json()["running"] is False


# ---------------------------------------------------------------------------
# Acquisition control routes
# ---------------------------------------------------------------------------

_INIT_PAYLOAD = {
    "session": {
        "acquisition_path": "test_rce",
        "acquisition_name": "test_sess",
    },
    "settings": {},
    "camera_config": {},
}


def test_post_acquisition_init_ok(client):
    r = client.post(f"{API_PREFIX}/agent/acquisition/init", json=_INIT_PAYLOAD)
    assert r.status_code == 200
    assert r.json()["success"] is True


def test_post_acquisition_preview_ok(client):
    r = client.post(f"{API_PREFIX}/agent/acquisition/preview")
    assert r.status_code == 200
    assert r.json()["success"] is True


def test_post_acquisition_record_ok(client):
    r = client.post(f"{API_PREFIX}/agent/acquisition/record")
    assert r.status_code == 200
    assert r.json()["success"] is True


def test_post_acquisition_stop_ok(client):
    r = client.post(
        f"{API_PREFIX}/agent/acquisition/stop",
        params={"acquisition_uuid": str(uuid4())},
    )
    assert r.status_code == 200
    assert r.json()["success"] is True


# ---------------------------------------------------------------------------
# Agent disk estimate


def test_disk_estimate_uses_the_encoder_bitrate(monkeypatch):
    request = AgentAcquisitionRequest.model_validate(
        {
            "session": {"acquisition_path": "rce_test", "acquisition_name": "sess"},
            "settings": {"max_recording_duration_sec": 3600},
            "camera_config": {},
        }
    )

    def check(free: float, bitrate: int | None = None) -> bool:
        if bitrate is not None:
            params = request.camera_config.get_camera_params()
            params.encoder_params.bitrate = bitrate
        monkeypatch.setattr(
            agent_module,
            "get_data_dir_disk_usage",
            lambda data_dir: DiskUsageResponse(total_gb=100, used_gb=0, free_gb=free),
        )
        fake = SimpleNamespace(
            config=SimpleNamespace(data_dir="/tmp", instance_name="cam01"),
            _logger=SimpleNamespace(info=lambda msg: None),
        )
        return Agent.has_sufficient_disk_space(fake, request)  # type: ignore[arg-type]

    # 1 h at the default 10 Mbit/s is 4.19 GiB, 5.03 GiB with the 20 % margin
    assert check(free=5.1) is True
    assert check(free=4.9) is False
    # 1 h at 20 Mbit/s needs twice that
    assert check(free=9.9, bitrate=20_000_000) is False
    assert check(free=10.1, bitrate=20_000_000) is True


# ---------------------------------------------------------------------------
# Failed acquisition commands: non-2xx with the same {success, error} body
# ---------------------------------------------------------------------------

API = "/api/v1/agent/acquisition"

_FAIL_INIT_PAYLOAD = {
    "session": {"acquisition_path": "rce_test", "acquisition_name": "sess"},
    "settings": {},
    "camera_config": {},
}


# ---------------------------------------------------------------------------
# Real AgentAPIInterface over a fake agent and process manager


def _reply(success=True, error=None, error_code=None):
    return {"success": success, "error": error, "error_code": error_code}


def _body(reply):
    """Reply body of the agent for a manager reply: error_code only on failure."""
    return {**reply, "error_code": None if reply["success"] else reply["error_code"]}


class _FakeManager:
    def __init__(self, reply=None, running_uuid=None):
        self.reply = reply or _reply()
        self.running_uuid = running_uuid
        self.stop_calls: list = []

    def is_live_acquisition(self, acquisition_uuid):
        return False

    def create_process(self, **_):
        return self.reply

    def start_preview(self):
        return self.reply

    def start_recording(self):
        return self.reply

    def stop_acquisition_reply(self, acquisition_uuid):
        self.stop_calls.append(acquisition_uuid)
        return self.reply

    def get_acquisition_uuid(self):
        return self.running_uuid


def _client(manager: _FakeManager, disk_ok: bool = True) -> TestClient:
    agent = SimpleNamespace(
        acquisition_process_mgr=manager,
        has_sufficient_disk_space=lambda acquisition_request: disk_ok,
        create_acquisition_paths=lambda **_: None,
        acquisition_dir=lambda acquisition_path: None,
        with_hardware=lambda acquisition_request: acquisition_request,
    )
    app = create_api()
    app.state.agent_interface = AgentAPIInterface(agent)  # type: ignore[arg-type]
    return TestClient(app)


@pytest.mark.parametrize(
    ("reply", "status"),
    [
        (_reply(), 200),
        (_reply(False, "an acquisition process already exists", WRONG_STATE), 409),
        (_reply(False, "Failed to initialize: no cameras", ACQUISITION_FAILED), 503),
        (_reply(False, "init timed out", None), 503),
    ],
)
def test_init_status_codes(reply, status):
    r = _client(_FakeManager(reply)).post(f"{API}/init", json=_FAIL_INIT_PAYLOAD)
    assert r.status_code == status
    assert r.json() == _body(reply)


def test_init_insufficient_disk_is_507():
    client = _client(_FakeManager(), disk_ok=False)
    r = client.post(f"{API}/init", json=_FAIL_INIT_PAYLOAD)
    assert r.status_code == 507
    assert r.json() == _body(
        _reply(False, "Insufficient disk space", INSUFFICIENT_STORAGE)
    )


def test_init_invalid_config_is_422_with_failure_body():
    payload = {**_FAIL_INIT_PAYLOAD, "settings": {"max_recording_duration_sec": -1}}
    r = _client(_FakeManager()).post(f"{API}/init", json=payload)
    assert r.status_code == 422
    body = r.json()
    assert body["success"] is False
    assert body["error_code"] == INVALID_REQUEST
    assert "max_recording_duration_sec" in body["error"]
    assert body["detail"]


@pytest.mark.parametrize("route", ["preview", "record"])
@pytest.mark.parametrize(
    ("reply", "status"),
    [
        (_reply(), 200),
        (_reply(False, "no acquisition process (init first)", WRONG_STATE), 409),
        (_reply(False, "camera mismatch wording", ACQUISITION_FAILED), 503),
        (_reply(False, "reworded state error", WRONG_STATE), 409),
        (_reply(False, "stop needs the acquisition_uuid", INVALID_REQUEST), 422),
        (_reply(False, "no reply within 10.0 s", ACQUISITION_FAILED), 503),
    ],
)
def test_preview_record_status_codes(route, reply, status):
    # The status follows the error_code alone, whatever the error text says
    r = _client(_FakeManager(reply)).post(f"{API}/{route}")
    assert r.status_code == status
    assert r.json() == _body(reply)


def test_stop_ok():
    uuid = uuid4()
    manager = _FakeManager(running_uuid=uuid)
    r = _client(manager).post(f"{API}/stop", params={"acquisition_uuid": str(uuid)})
    assert r.status_code == 200
    assert r.json() == {"success": True, "error": None, "error_code": None}
    assert [str(u) for u in manager.stop_calls] == [str(uuid)]


def test_stop_uuid_mismatch_is_409_and_leaves_the_acquisition():
    manager = _FakeManager(running_uuid=uuid4())
    r = _client(manager).post(f"{API}/stop", params={"acquisition_uuid": str(uuid4())})
    assert r.status_code == 409
    assert r.json()["success"] is False
    assert "mismatch" in r.json()["error"]
    assert manager.stop_calls == []


@pytest.mark.parametrize(
    ("reply", "status"),
    [
        (_reply(False, "Stop rejected: uuid", UUID_MISMATCH), 409),
        (_reply(False, "no acquisition process", WRONG_STATE), 409),
        (_reply(False, "Failed to stop: camera", ACQUISITION_FAILED), 503),
    ],
)
def test_stop_status_follows_the_manager_error_code(reply, status):
    manager = _FakeManager(reply=reply)
    r = _client(manager).post(f"{API}/stop", params={"acquisition_uuid": str(uuid4())})
    assert r.status_code == status
    assert len(manager.stop_calls) == 1


def test_stop_invalid_uuid_is_422():
    manager = _FakeManager(running_uuid=uuid4())
    r = _client(manager).post(f"{API}/stop", params={"acquisition_uuid": "nope"})
    assert r.status_code == 422
    assert r.json()["success"] is False
    assert manager.stop_calls == []


def test_stop_missing_uuid_is_422_with_failure_body():
    r = _client(_FakeManager()).post(f"{API}/stop")
    assert r.status_code == 422
    assert r.json()["success"] is False
    assert "acquisition_uuid" in r.json()["error"]


# ---------------------------------------------------------------------------
# Route mapping of interface errors


class _RaisingInterface:
    def __init__(self, exc: Exception):
        self.exc = exc

    def acquisition_init(self, acquisition_request: AgentAcquisitionRequest):
        raise self.exc

    def acquisition_stop(self, acquisition_uuid):
        raise self.exc


def test_route_returns_status_and_body_of_request_error():
    err = AcquisitionRequestError(
        507, AcquisitionInitResponse(success=False, error="disk")
    )
    app = create_api()
    app.state.agent_interface = _RaisingInterface(err)
    r = TestClient(app).post(f"{API}/init", json=_FAIL_INIT_PAYLOAD)
    assert r.status_code == 507
    assert r.json() == {"success": False, "error": "disk", "error_code": None}


def test_route_maps_runtime_error_to_409_body():
    app = create_api()
    app.state.agent_interface = _RaisingInterface(RuntimeError("busy"))
    r = TestClient(app).post(f"{API}/stop", params={"acquisition_uuid": str(uuid4())})
    assert r.status_code == 409
    assert r.json() == {"success": False, "error": "busy", "error_code": WRONG_STATE}


def test_failure_status_code_by_error_code():
    assert failure_status_code(None) == 503
    assert failure_status_code("unknown") == 503
    assert failure_status_code(UUID_MISMATCH) == 409
    assert failure_status_code(WRONG_STATE) == 409
    assert failure_status_code(INVALID_REQUEST) == 422
    assert failure_status_code(ACQUISITION_FAILED) == 503
    assert failure_status_code(INSUFFICIENT_STORAGE) == 507


def test_post_acquisition_init_unknown_key_is_422(client):
    payload = {**_INIT_PAYLOAD, "settings": {"max_duration": 5}}
    r = client.post(f"{API_PREFIX}/agent/acquisition/init", json=payload)
    assert r.status_code == 422
    assert r.json()["success"] is False
    assert "max_duration" in r.json()["error"]


@pytest.mark.parametrize(
    "session",
    [
        {"acquisition_path": "/etc", "acquisition_name": "x"},
        {"acquisition_path": "a/../../b", "acquisition_name": "x"},
        {"acquisition_path": "~/x", "acquisition_name": "x"},
        {"acquisition_path": "a", "acquisition_name": "../x"},
        {"acquisition_path": "a", "acquisition_name": ""},
    ],
)
def test_post_acquisition_init_path_outside_data_dir_is_422(client, session):
    payload = {**_INIT_PAYLOAD, "session": session}
    r = client.post(f"{API_PREFIX}/agent/acquisition/init", json=payload)
    assert r.status_code == 422
    body = r.json()
    assert body["success"] is False
    assert body["error_code"] == INVALID_REQUEST
    assert "acquisition_" in body["error"]


def test_init_symlink_out_of_data_dir_is_422(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "escape").symlink_to(tmp_path)
    real = Agent.__new__(Agent)
    real.config = AgentConfig(instance_name="cam-a", data_dir=data_dir)
    manager = _FakeManager()
    agent = SimpleNamespace(
        acquisition_process_mgr=manager,
        has_sufficient_disk_space=lambda acquisition_request: True,
        create_acquisition_paths=lambda **_: None,
        acquisition_dir=real.acquisition_dir,
    )
    app = create_api()
    app.state.agent_interface = AgentAPIInterface(agent)  # type: ignore[arg-type]
    payload = {
        **_FAIL_INIT_PAYLOAD,
        "session": {"acquisition_path": "escape/x", "acquisition_name": "s"},
    }
    r = TestClient(app).post(f"{API}/init", json=payload)
    assert r.status_code == 422
    assert r.json()["error_code"] == INVALID_REQUEST
    assert "outside the agent data_dir" in r.json()["error"]
    assert real.acquisition_dir("sub/dir") == (data_dir / "sub" / "dir").resolve()
