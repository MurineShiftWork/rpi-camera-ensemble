"""msw backend -> conductor -> agent API -> acquisition process -> fake camera.

One real agent per test, serving on a free local port, with the acquisition in a
spawned process: the same path as on a rig, without a Pi.
"""

from __future__ import annotations

import socket
import time

import numpy as np
import pytest
import yaml

pytest.importorskip("fastapi")
pytest.importorskip("aiohttp")
camera = pytest.importorskip("msw_plugin_api.camera")

from conftest import fake_camera_config  # noqa: E402

from rpi_camera_ensemble import API_PREFIX  # noqa: E402
from rpi_camera_ensemble.agent.agent import Agent  # noqa: E402
from rpi_camera_ensemble.agent.api_thread import AgentAPIThread  # noqa: E402
from rpi_camera_ensemble.config.agent import AgentConfig  # noqa: E402
from rpi_camera_ensemble.integrations.msw import RceBackend  # noqa: E402

FPS = 50


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_listening(port: int, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.05)
    raise TimeoutError(f"agent API not listening on {port}")


@pytest.fixture
def agent(tmp_path):
    port = _free_port()
    config = AgentConfig(
        instance_name="cam01",
        api_host="127.0.0.1",
        api_port=port,
        data_dir=tmp_path / "agent-data",
        log_dir=tmp_path / "agent-logs",
    )
    agent = Agent(config)
    api = AgentAPIThread(
        instance_name="cam01",
        host="127.0.0.1",
        port=port,
        api_prefix=API_PREFIX,
        state={"agent_interface": agent.agent_api_interface, "api_token": None},
    )
    api.start()
    agent._api_thread = api  # reported in /agent/status, which preflight checks
    _wait_listening(port)
    yield agent
    agent.acquisition_process_mgr.destroy_process()


@pytest.fixture
def ensemble_yaml(tmp_path, agent):
    camera_config = fake_camera_config(FPS).model_dump(mode="json")
    camera_config["description"] = "top"
    path = tmp_path / "ensemble.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                # short, so the agent's disk estimate fits a CI runner
                "settings": {"max_recording_duration_sec": 60},
                "agents": {
                    "cam01": {
                        "api_url": f"http://127.0.0.1:{agent.config.api_port}"
                        f"/{API_PREFIX.strip('/')}",
                        "camera_config": camera_config,
                    }
                },
            }
        )
    )
    return path


def test_a_session_records_and_saves_the_frames(tmp_path, agent, ensemble_yaml):
    backend = RceBackend(output_dir=tmp_path / "host")
    backend.configure({"config": str(ensemble_yaml)}, [camera.CameraUnitSpec("top")])
    target = camera.CameraTarget(
        acqdir=str(tmp_path / "host" / "sub" / "video"),
        basename="vid",
        host_relpath="sub/beh",
        host_name="beh",
    )
    try:
        started = backend.start(target)
        assert [r.state for r in started] == [camera.UNIT_RECORDING], started
        time.sleep(1.0)
        stopped = backend.stop("completed")
        assert [r.state for r in stopped] == [camera.UNIT_STOPPED], stopped
    finally:
        backend.close()

    out = list((tmp_path / "agent-data" / "sub" / "beh").rglob("*ttl_out*"))
    assert len(out) == 1, out
    frames = len(np.load(out[0])["sensor_ts"])
    assert 0.6 * FPS <= frames <= 2.0 * FPS
    assert not agent.acquisition_process_mgr.is_running


def test_reset_over_the_api_ends_the_recording(tmp_path, agent, ensemble_yaml):
    import httpx

    backend = RceBackend(output_dir=tmp_path / "host")
    backend.configure({"config": str(ensemble_yaml)}, [camera.CameraUnitSpec("top")])
    target = camera.CameraTarget(
        acqdir=str(tmp_path / "host" / "sub" / "video"),
        basename="vid",
        host_relpath="sub/beh",
        host_name="beh",
    )
    base = f"http://127.0.0.1:{agent.config.api_port}/{API_PREFIX.strip('/')}"
    try:
        backend.start(target)
        status = httpx.get(f"{base}/agent/acquisition/status").json()
        assert status["agent_state"] == "recording"
        reply = httpx.post(f"{base}/agent/acquisition/reset", timeout=30)
        assert reply.status_code == 200 and reply.json()["success"]
        status = httpx.get(f"{base}/agent/acquisition/status").json()
        assert status["agent_state"] == "idle"
        assert status["last_session"]["result"] == "reset"
    finally:
        backend.close()


def test_preflight_refuses_a_stale_recording_and_reset_ends_it(
    tmp_path, agent, ensemble_yaml, make_request
):
    # A host process killed mid-session leaves the agent recording
    iface = agent.agent_api_interface
    assert iface.acquisition_init(
        make_request("old_run", max_recording_duration_sec=60)  # CI disk estimate
    ).success
    assert iface.acquisition_start_record().success

    backend = RceBackend(output_dir=tmp_path / "host")
    backend.configure({"config": str(ensemble_yaml)}, [camera.CameraUnitSpec("top")])
    try:
        (pre,) = backend.preflight()
        assert (pre.state, pre.error_code) == (camera.UNIT_FAILED, "agent_busy"), pre
        assert "'old_run'" in pre.error and "msw cameras reset --setup" in pre.error
        assert agent.acquisition_process_mgr.is_running  # preflight never resets

        (reset,) = backend.reset()
        assert (reset.state, reset.ok) == (camera.UNIT_READY, True), reset
        status = iface.acquisition_status
        assert status.agent_state == "idle"
        assert status.last_session.result == "reset"
        assert status.last_session.acquisition_name == "old_run"
        (pre,) = backend.preflight()
        assert pre.state == camera.UNIT_READY, pre

        conductor = backend._conductor
        loop = conductor._loop
    finally:
        backend.close()
    # the conductor closes its event loop, and a second stop does nothing
    assert loop.is_closed() and conductor._loop is None
    conductor.stop()
    # the stale recording's files were saved
    assert list((tmp_path / "agent-data" / "sub" / "run").rglob("*ttl_out*"))
