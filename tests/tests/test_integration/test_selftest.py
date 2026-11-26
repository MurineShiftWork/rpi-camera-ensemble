"""The agent's camera selftest on the fake camera: a result, no files, no session."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from conftest import fake_camera_config

from rpi_camera_ensemble.acquisition.process.manager import AcquisitionProcessManager
from rpi_camera_ensemble.acquisition.process.models import (
    ACQUISITION_FAILED,
    NO_FRAMES,
    WRONG_STATE,
)
from rpi_camera_ensemble.config.acquisition import AcquisitionPaths, AgentState
from rpi_camera_ensemble.config.selftest import AgentSelftestRequest

FPS = 50.0  # the conftest fake camera


def _selftest(**kw) -> AgentSelftestRequest:
    return AgentSelftestRequest(camera_config=fake_camera_config(), **kw)


def _files(root):
    return sorted(p for p in root.rglob("*") if p.is_file())


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    """The selftest process starts here; it must leave nothing in it."""
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_selftest_checks_a_burst_and_leaves_nothing(workdir):
    mgr = AcquisitionProcessManager(instance_name="cam1")
    reply, result = mgr.selftest(_selftest(frames=10, timeout_s=2.0))

    assert reply["success"], reply
    assert result is not None and result.ok
    assert result.frames == result.frames_requested == 10
    assert result.fps_expected == FPS
    assert 0.7 * FPS <= result.fps_measured <= 1.3 * FPS
    assert result.frame_bytes_min and result.frame_bytes_min > 0
    assert result.started <= result.ended
    assert mgr.last_selftest == result
    assert mgr.last_session is None
    assert mgr.state == AgentState.IDLE
    assert mgr.get_status().last_selftest == result
    assert _files(workdir) == []


def test_too_few_frames_fail_without_files(workdir):
    mgr = AcquisitionProcessManager(instance_name="cam1")
    reply, result = mgr.selftest(_selftest(frames=200, timeout_s=0.2))

    assert not reply["success"]
    assert reply["error_code"] == NO_FRAMES
    assert result is not None and not result.ok
    assert result.frames < 200 and "of 200 frames" in result.reason
    assert mgr.last_selftest == result
    assert mgr.state == AgentState.IDLE
    assert _files(workdir) == []


def test_selftest_is_refused_during_a_session_and_keeps_its_records(
    tmp_path, make_request
):
    request = make_request()
    paths = AcquisitionPaths(
        data_root=tmp_path,
        acquisition_path=request.session.acquisition_path,
        basename=request.session.acquisition_name,
        instance_name="cam1",
    )
    paths.ensure_dirs()
    mgr = AcquisitionProcessManager(instance_name="cam1")
    try:
        _, before = mgr.selftest(_selftest())
        assert mgr.create_process(request, paths)["success"]
        session = mgr.last_session.model_copy()

        reply, result = mgr.selftest(_selftest())

        assert reply["error_code"] == WRONG_STATE and result is None
        assert mgr.is_live_acquisition(request.session.acquisition_uuid)
        assert mgr.last_session == session
        assert mgr.last_selftest == before
        assert mgr.stop_acquisition_reply(request.session.acquisition_uuid)["success"]
    finally:
        mgr.destroy_process()

    ended = mgr.last_session.model_copy()
    _, after = mgr.selftest(_selftest())
    assert after.ok
    assert mgr.last_session == ended  # a selftest is not a session


def test_an_exception_is_a_failed_selftest(monkeypatch):
    mgr = AcquisitionProcessManager(instance_name="cam1")

    def broken(request, init_timeout):
        raise OSError("queue broke")

    monkeypatch.setattr(mgr, "_run_selftest", broken)
    reply, result = mgr.selftest(_selftest())

    assert not reply["success"] and reply["error_code"] == ACQUISITION_FAILED
    assert result is not None and not result.ok
    assert "queue broke" in result.reason
    assert mgr.last_selftest == result


# API


def _client(mgr):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from rpi_camera_ensemble.agent.agent_api_interface import AgentAPIInterface
    from rpi_camera_ensemble.agent.api.factory import create_api

    app = create_api()
    agent = SimpleNamespace(acquisition_process_mgr=mgr)
    app.state.agent_interface = AgentAPIInterface(agent)  # type: ignore[arg-type]
    return TestClient(app)


API = "/api/v1/agent/acquisition"


def test_api_selftest_ok_and_failed(workdir):
    client = _client(AcquisitionProcessManager(instance_name="cam1"))
    camera = fake_camera_config().model_dump(mode="json")

    r = client.post(f"{API}/selftest", json={"camera_config": camera, "frames": 5})
    assert r.status_code == 200, r.text
    assert r.json()["success"] and r.json()["selftest"]["frames"] == 5

    r = client.post(
        f"{API}/selftest",
        json={"camera_config": camera, "frames": 200, "timeout_s": 0.2},
    )
    assert r.status_code == 503
    body = r.json()
    assert body["error_code"] == NO_FRAMES and not body["selftest"]["ok"]

    status = client.get(f"{API}/status").json()
    assert status["last_selftest"]["ok"] is False
    assert status["last_session"] is None
    assert _files(workdir) == []


def test_api_selftest_refused_with_409():
    mgr = AcquisitionProcessManager(instance_name="cam1")
    mgr._process = SimpleNamespace(is_alive=lambda: True, exitcode=None)  # type: ignore[assignment]
    r = _client(mgr).post(f"{API}/selftest")
    assert r.status_code == 409
    assert r.json()["error_code"] == WRONG_STATE
    assert mgr.last_selftest is None
    mgr._process = None


@pytest.mark.parametrize("body", [{"frames": 1}, {"frames": 10_000}, {"timeout_s": 60}])
def test_api_selftest_limits_are_capped(body):
    r = _client(AcquisitionProcessManager(instance_name="cam1")).post(
        f"{API}/selftest", json=body
    )
    assert r.status_code == 422
