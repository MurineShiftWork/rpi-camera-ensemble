"""The agent's acquisition process records the fake camera end to end."""

from __future__ import annotations

import time

import numpy as np

from rpi_camera_ensemble.acquisition.process.manager import AcquisitionProcessManager
from rpi_camera_ensemble.acquisition.process.models import UUID_MISMATCH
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
