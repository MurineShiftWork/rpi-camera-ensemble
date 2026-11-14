"""Bearer token on the agent API, its sources and the conductor side."""

import logging

import pytest
import yaml

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from test_agent_api import (  # noqa: E402
    _INIT_PAYLOAD,
    _StubInterface,
)

from rpi_camera_ensemble.agent.api.factory import create_api  # noqa: E402
from rpi_camera_ensemble.config.acquisition import (  # noqa: E402
    EnsembleAcquisitionConfig,
)
from rpi_camera_ensemble.config.agent import AgentConfig  # noqa: E402

API = "/api/v1/agent"
TOKEN = "example-token"

PROTECTED = [
    ("post", "/acquisition/init", {"json": _INIT_PAYLOAD}),
    ("post", "/acquisition/preview", {}),
    ("post", "/acquisition/record", {}),
    ("post", "/acquisition/stop", {"params": {"acquisition_uuid": "x"}}),
    ("get", "/logs", {}),
    ("get", "/config", {}),
]
OPEN = ["/status", "/info", "/acquisition/status", "/acquisition/uuid"]


def _client(token=TOKEN) -> TestClient:
    app = create_api(api_token=token)
    app.state.agent_interface = _StubInterface()
    return TestClient(app)


@pytest.mark.parametrize("method, path, kwargs", PROTECTED)
@pytest.mark.parametrize("header", [None, "Bearer wrong-token", f"Basic {TOKEN}"])
def test_protected_routes_need_the_token(method, path, kwargs, header):
    headers = {"Authorization": header} if header else {}
    r = getattr(_client(), method)(f"{API}{path}", headers=headers, **kwargs)
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"
    if path.startswith("/acquisition"):
        assert r.json() == {
            "success": False,
            "error": "missing or invalid API token",
            "error_code": "unauthorized",
        }


@pytest.mark.parametrize("method, path, kwargs", PROTECTED)
def test_protected_routes_with_the_token(method, path, kwargs):
    headers = {"Authorization": f"Bearer {TOKEN}"}
    r = getattr(_client(), method)(f"{API}{path}", headers=headers, **kwargs)
    assert r.status_code == 200


def test_unauthenticated_init_is_refused_before_validation():
    r = _client().post(f"{API}/acquisition/init", json={"bad": 1})
    assert r.status_code == 401


@pytest.mark.parametrize("path", OPEN)
def test_status_and_info_stay_open(path):
    assert _client().get(f"{API}{path}").status_code == 200


@pytest.mark.parametrize("method, path, kwargs", PROTECTED)
def test_no_token_configured_leaves_the_api_open(method, path, kwargs):
    r = getattr(_client(token=None), method)(f"{API}{path}", **kwargs)
    assert r.status_code == 200


def test_agent_config_masks_the_token():
    class Stub(_StubInterface):
        @property
        def agent_config(self):
            return AgentConfig(instance_name="cam-a", api_token=TOKEN)

    app = create_api(api_token=TOKEN)
    app.state.agent_interface = Stub()
    r = TestClient(app).get(
        f"{API}/config", headers={"Authorization": f"Bearer {TOKEN}"}
    )
    assert r.status_code == 200
    assert TOKEN not in r.text


def test_agent_token_sources(monkeypatch, tmp_path):
    monkeypatch.delenv("RCE_API_TOKEN", raising=False)
    assert AgentConfig(instance_name="cam-a").resolved_api_token() is None
    monkeypatch.setenv("RCE_API_TOKEN", "env-token")
    assert AgentConfig(instance_name="cam-a").resolved_api_token() == "env-token"
    path = tmp_path / "agent.yaml"
    path.write_text(yaml.safe_dump({"instance_name": "cam-a", "api_token": TOKEN}))
    assert AgentConfig.from_yaml(path).resolved_api_token() == TOKEN
    monkeypatch.setenv("RCE_API_TOKEN", " ")
    assert AgentConfig(instance_name="cam-a").resolved_api_token() is None


def test_agent_warns_without_a_token(monkeypatch, tmp_path, caplog):
    import rpi_camera_ensemble.agent.agent as agent_module

    class _Thread:
        def __init__(self, *args, **kwargs):
            self.kwargs = kwargs
            self.name = "stub"

        def start(self):
            pass

        def is_alive(self):
            return True

    monkeypatch.delenv("RCE_API_TOKEN", raising=False)
    monkeypatch.setattr(agent_module, "AgentAPIThread", _Thread)
    monkeypatch.setattr(agent_module, "MaintenanceLogCheck", _Thread)
    monkeypatch.setattr(agent_module.signal, "signal", lambda *a: None)
    config = AgentConfig(instance_name="cam-a", data_dir=tmp_path, log_dir=tmp_path)
    with caplog.at_level(logging.WARNING):
        agent = agent_module.Agent(config)
        agent.start()
    assert "No API token configured" in caplog.text
    assert agent._api_thread.kwargs["state"]["api_token"] is None

    caplog.clear()
    monkeypatch.setenv("RCE_API_TOKEN", TOKEN)
    with caplog.at_level(logging.WARNING):
        agent.start()
    assert "No API token configured" not in caplog.text
    assert agent._api_thread.kwargs["state"]["api_token"] == TOKEN


def test_ensemble_token_is_never_saved(tmp_path):
    ensemble = EnsembleAcquisitionConfig.model_validate(
        {
            "api_token": TOKEN,
            "agents": {"cam01": {"api_url": "cam-a.local", "camera_config": {}}},
        }
    )
    assert ensemble.api_token.get_secret_value() == TOKEN
    ensemble.to_yaml(tmp_path / "e.yaml")
    ensemble.initialize_session("sub", "acq")
    ensemble.to_session_metadata_yaml(tmp_path / "s.yaml")
    for name in ("e.yaml", "s.yaml"):
        text = (tmp_path / name).read_text()
        assert TOKEN not in text
        assert "api_token" not in text
