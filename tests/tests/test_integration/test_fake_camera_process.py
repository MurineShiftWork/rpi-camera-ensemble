"""The agent's acquisition process records the fake camera end to end."""

from __future__ import annotations

import time

import numpy as np
from conftest import fake_camera_config

from rpi_camera_ensemble.acquisition.process.manager import AcquisitionProcessManager
from rpi_camera_ensemble.acquisition.process.models import NO_FRAMES, UUID_MISMATCH
from rpi_camera_ensemble.config.acquisition import AcquisitionPaths

FPS = 50.0  # the conftest fake camera


def _paths(tmp_path, request) -> AcquisitionPaths:
    paths = AcquisitionPaths(
        data_root=tmp_path,
        acquisition_path=request.session.acquisition_path,
        basename=request.session.acquisition_name,
        instance_name="cam1",
    )
    paths.ensure_dirs()
    return paths


def test_init_preview_record_stop_saves_the_frames(tmp_path, make_request):
    request = make_request()
    paths = _paths(tmp_path, request)
    mgr = AcquisitionProcessManager(instance_name="cam1")
    try:
        assert mgr.create_process(request, paths)["success"]
        assert mgr.start_preview()["success"]
        assert mgr.start_recording()["success"]
        time.sleep(1.0)
        status = mgr.get_status()
        assert status.status == "recording"
        assert status.debug_info.frames > 0
        assert status.heartbeat_age_s < 1.0  # published while recording
        uuid = request.session.acquisition_uuid
        assert mgr.stop_acquisition_reply(uuid)["success"]
    finally:
        mgr.destroy_process()

    ts = np.load(paths.ttl_out)
    frames = len(ts["sensor_ts"])
    assert 0.7 * FPS <= frames <= 1.5 * FPS
    period = np.diff(ts["monotonic_ts"]) / 1e9
    assert abs(np.median(period) - 1 / FPS) < 0.2 / FPS
    lines = paths.video.read_text().splitlines()
    assert len(lines) == frames


def test_wrong_uuid_stop_leaves_the_recording(tmp_path, make_request):
    request = make_request()
    mgr = AcquisitionProcessManager(instance_name="cam1")
    try:
        assert mgr.create_process(request, _paths(tmp_path, request))["success"]
        assert mgr.start_recording()["success"]
        reply = mgr.stop_acquisition_reply("00000000-0000-0000-0000-000000000000")
        assert reply["error_code"] == UUID_MISMATCH
        assert mgr.get_status().status == "recording"
        assert mgr.stop_acquisition_reply(request.session.acquisition_uuid)["success"]
    finally:
        mgr.destroy_process()


def test_states_through_a_session_and_the_record_after_it(tmp_path, make_request):
    request = make_request()
    mgr = AcquisitionProcessManager(instance_name="cam1")
    states = [mgr.get_status().agent_state]
    try:
        mgr.create_process(request, _paths(tmp_path, request))
        states.append(mgr.get_status().agent_state)
        mgr.start_preview()
        states.append(mgr.get_status().agent_state)
        mgr.start_recording()
        states.append(mgr.get_status().agent_state)
        time.sleep(0.2)  # a few frames, or the stop reports no_frames
        mgr.stop_acquisition_reply(request.session.acquisition_uuid)
        states.append(mgr.get_status().agent_state)
    finally:
        mgr.destroy_process()
    assert states == ["idle", "ready", "previewing", "recording", "idle"]
    last = mgr.get_status().last_session
    assert last.acquisition_uuid == request.session.acquisition_uuid
    assert last.result == "stopped" and last.ended >= last.started


def test_reset_ends_a_recording_and_saves_its_files(tmp_path, make_request):
    request = make_request()
    paths = _paths(tmp_path, request)
    mgr = AcquisitionProcessManager(instance_name="cam1")
    try:
        mgr.create_process(request, paths)
        mgr.start_recording()
        time.sleep(0.3)
        assert mgr.reset()["success"]
    finally:
        mgr.destroy_process()
    status = mgr.get_status()
    assert status.agent_state == "idle" and status.last_session.result == "reset"
    assert len(np.load(paths.ttl_out)["sensor_ts"]) > 0


def test_a_dead_process_is_failed_until_reset(tmp_path, make_request):
    request = make_request()
    mgr = AcquisitionProcessManager(instance_name="cam1")
    try:
        mgr.create_process(request, _paths(tmp_path, request))
        mgr.start_recording()
        mgr._process.kill()
        mgr._process.join(timeout=5)
        assert mgr.get_status().agent_state == "failed"
        refused = mgr.create_process(make_request("run2"), _paths(tmp_path, request))
        assert not refused["success"]
        assert mgr.reset()["success"]
        assert mgr.get_status().agent_state == "idle"
        assert mgr.last_session.result == "died"
        assert mgr.create_process(make_request("run2"), _paths(tmp_path, request))[
            "success"
        ]
    finally:
        mgr.destroy_process()


def test_the_agent_stops_a_recording_at_its_max_duration(tmp_path, make_request):
    request = make_request(max_recording_duration_sec=1)
    paths = _paths(tmp_path, request)
    mgr = AcquisitionProcessManager(instance_name="cam1")
    try:
        mgr.create_process(request, paths)
        mgr.start_recording()
        deadline = time.monotonic() + 15
        while mgr.get_status().agent_state != "idle" and time.monotonic() < deadline:
            time.sleep(0.2)
    finally:
        mgr.destroy_process()
    assert mgr.get_status().agent_state == "idle"
    assert mgr.last_session.result == "max_duration"
    frames = len(np.load(paths.ttl_out)["sensor_ts"])
    assert 0.8 * FPS <= frames <= 3 * FPS


def test_a_recording_without_frames_stops_failed_with_its_files(tmp_path, make_request):
    request = make_request()
    request.camera_config = fake_camera_config(fps=1)  # first frame after 1 s
    paths = _paths(tmp_path, request)
    mgr = AcquisitionProcessManager(instance_name="cam1")
    try:
        assert mgr.create_process(request, paths)["success"]
        assert mgr.start_recording()["success"]
        reply = mgr.stop_acquisition_reply(request.session.acquisition_uuid)
    finally:
        mgr.destroy_process()
    assert not reply["success"] and reply["error_code"] == NO_FRAMES
    status = mgr.get_status()
    assert status.agent_state == "idle"
    assert status.last_session.result == "failed"
    assert "0 frames" in status.last_session.error
    assert len(np.load(paths.ttl_out)["sensor_ts"]) == 0
