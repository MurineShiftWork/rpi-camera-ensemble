import pytest

pytest.importorskip("fastapi")  # skip entire module if agent extra not installed

from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

import rpi_camera_ensemble.agent.agent as agent_module
from rpi_camera_ensemble.agent.agent import Agent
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
    AgentStatusResponse,
    DiskUsageResponse,
)

API_PREFIX = "/api/v1"


class _StubInterface:
    """Minimal stub for AgentAPIInterface - no Agent process needed."""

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
        "acquisition_path": "/tmp/test_rce",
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
