"""Every stop path saves the timing files; a stop for another session ends nothing."""

import logging
import queue
from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import pytest

from rpi_camera_ensemble.acquisition.acquisition import Acquisition, UUIDMismatchError
from rpi_camera_ensemble.acquisition.process import manager as manager_mod
from rpi_camera_ensemble.acquisition.process.manager import AcquisitionProcessManager
from rpi_camera_ensemble.acquisition.process.models import (
    ACQUISITION_FAILED,
    INVALID_REQUEST,
    UUID_MISMATCH,
)
from rpi_camera_ensemble.acquisition.process.process import AcquisitionProcess
from rpi_camera_ensemble.config.camera.camera import CameraStatus
from rpi_camera_ensemble.utils.atomic import atomic_open, atomic_savez
from rpi_camera_ensemble.utils.ttl.mixin import TTLDataMixin


class FakeTTL(TTLDataMixin):
    def __init__(self, events):
        self._events = events
        self.recording = True

    def get_events(self):
        return self._events

    def is_recording(self):
        return self.recording

    def stop_recording(self):
        self.recording = False


class FakeCamera:
    def __init__(self, status=CameraStatus.RECORDING):
        self.status = status
        self.last_error = None
        self.cleaned = False

    @property
    def is_previewing(self):
        return self.status == CameraStatus.PREVIEWING

    @property
    def is_recording(self):
        return self.status == CameraStatus.RECORDING

    def stop(self):
        self.status = CameraStatus.STOPPED
        return True

    def frame_stats(self):
        return {}

    def cleanup(self):
        self.cleaned = True


def make_acquisition(tmp_path, status=CameraStatus.RECORDING):
    acq = Acquisition.__new__(Acquisition)
    acq.logger = logging.getLogger("test")
    acq.session = SimpleNamespace(
        acquisition_uuid=uuid4(), acquisition_start_time=datetime.now()
    )
    acq.paths = SimpleNamespace(
        ttl_in=tmp_path / "s.ttl_in", debug_ttl_emitter=tmp_path / "s.emitter"
    )
    acq.camera = FakeCamera(status)
    acq.ttl_receiver = FakeTTL([(1.0, 1), (2.0, 0)])
    acq.ttl_emitter = FakeTTL([(1.5, 1)])
    acq.write_metadata = lambda: None
    return acq


def saved(tmp_path):
    return sorted(p.name for p in tmp_path.iterdir())


def test_wrong_uuid_raises_and_saves_nothing(tmp_path):
    acq = make_acquisition(tmp_path)
    with pytest.raises(UUIDMismatchError):
        acq.stop(uuid4())
    with pytest.raises(UUIDMismatchError):
        acq.stop("not-a-uuid")
    assert acq.camera.is_recording and saved(tmp_path) == []


@pytest.mark.parametrize(
    ("status", "ok"),
    [
        (CameraStatus.ERROR, False),
        (CameraStatus.INITIALIZED, True),  # init, then stop without a preview
    ],
)
def test_stop_when_not_recording_still_saves_ttl(tmp_path, status, ok):
    acq = make_acquisition(tmp_path, status)
    assert acq.stop(acq.session.acquisition_uuid) is ok
    assert saved(tmp_path) == ["s.emitter.npz", "s.ttl_in.npz"]
    assert not acq.ttl_receiver.recording


def test_cleanup_saves_ttl_once_after_stop(tmp_path):
    acq = make_acquisition(tmp_path)
    assert acq.stop(str(acq.session.acquisition_uuid)) is True
    acq.cleanup()  # second save would raise FileExistsError into the log
    assert saved(tmp_path) == ["s.emitter.npz", "s.ttl_in.npz"]
    assert np.load(tmp_path / "s.ttl_in.npz")["timestamp"].tolist() == [1.0, 2.0]


def test_cleanup_without_stop_saves_ttl(tmp_path):
    acq = make_acquisition(tmp_path)
    acq.cleanup()  # destroy or shutdown without a stop command
    assert acq.camera.cleaned
    assert saved(tmp_path) == ["s.emitter.npz", "s.ttl_in.npz"]


def test_atomic_write_leaves_no_partial_file(tmp_path):
    target = tmp_path / "x.npz"
    with pytest.raises(RuntimeError), atomic_open(target) as f:
        f.write(b"partial")
        raise RuntimeError("killed mid-save")
    assert saved(tmp_path) == []
    assert atomic_savez(tmp_path / "y", a=np.arange(3)) == tmp_path / "y.npz"
    assert saved(tmp_path) == ["y.npz"]


# Child command handling


def make_process(acq):
    proc = AcquisitionProcess.__new__(AcquisitionProcess)
    proc.acquisition = acq
    proc.logger = logging.getLogger("test")
    proc.response_queue = queue.Queue()
    proc.stop_signal = SimpleNamespace(flag=False)
    proc.stop_signal.set = lambda: setattr(proc.stop_signal, "flag", True)
    return proc


def test_child_rejects_wrong_uuid_and_keeps_running(tmp_path):
    proc = make_process(make_acquisition(tmp_path))
    proc.handle_stop(acquisition_uuid=str(uuid4()))
    reply = proc.response_queue.get_nowait()
    assert reply["success"] is False and reply["error_code"] == UUID_MISMATCH
    assert not proc.stop_signal.flag


def test_child_exits_after_stop_from_error(tmp_path):
    acq = make_acquisition(tmp_path, CameraStatus.ERROR)
    proc = make_process(acq)
    proc.handle_stop(acquisition_uuid=str(acq.session.acquisition_uuid))
    reply = proc.response_queue.get_nowait()
    assert reply["success"] is False and reply["error_code"] == ACQUISITION_FAILED
    assert proc.stop_signal.flag  # session over: the process exits and frees the camera


def test_child_stop_from_initialized_succeeds_and_exits(tmp_path):
    acq = make_acquisition(tmp_path, CameraStatus.INITIALIZED)
    proc = make_process(acq)
    proc.handle_stop(acquisition_uuid=str(acq.session.acquisition_uuid))
    reply = proc.response_queue.get_nowait()
    assert reply["success"] is True and reply["error"] is None
    assert proc.stop_signal.flag
    assert saved(tmp_path) == ["s.emitter.npz", "s.ttl_in.npz"]


def test_child_stop_without_uuid_is_an_invalid_request(tmp_path):
    proc = make_process(make_acquisition(tmp_path))
    proc.handle_stop()
    reply = proc.response_queue.get_nowait()
    assert reply["error_code"] == INVALID_REQUEST and not proc.stop_signal.flag


# Manager


class FakeProcess:
    """A live child; `exits_on` is the first escalation step that ends it."""

    pid = 4242

    def __init__(self, exits_on="signal"):
        self.exits_on = exits_on
        self.alive = True
        self.calls = []
        self.exitcode = None
        self.stop_signal = SimpleNamespace(set=lambda: self._step("signal"))

    def _step(self, name):
        self.calls.append(name)
        if name == self.exits_on:
            self.alive, self.exitcode = False, 0

    def is_alive(self):
        return self.alive

    def join(self, timeout=None):
        self.calls.append(("join", timeout))

    def terminate(self):
        self._step("terminate")

    def kill(self):
        self._step("kill")


def manager_with(process, reply):
    mgr = AcquisitionProcessManager(instance_name="test")
    mgr._process = process
    mgr._request = lambda command, timeout: reply
    return mgr


def test_manager_keeps_process_on_uuid_mismatch():
    proc = FakeProcess()
    reply = {"success": False, "error": "mismatch", "error_code": UUID_MISMATCH}
    mgr = manager_with(proc, reply)
    result = mgr.stop_acquisition_reply("other")
    assert result["error_code"] == UUID_MISMATCH and not result["success"]
    assert mgr._process is proc and proc.calls == []
    assert mgr.stop_acquisition("other") == (False, "mismatch")


@pytest.mark.parametrize("reply", [{"success": True, "error": None}, None])
def test_manager_destroys_after_stop_or_timeout(reply):
    proc = FakeProcess()
    mgr = manager_with(proc, reply)
    result = mgr.stop_acquisition_reply("uuid")
    assert result["success"] is (reply is not None) and mgr._process is None
    assert ("join", manager_mod.DESTROY_TIMEOUT_S) in proc.calls
    if reply is None:
        assert "no reply to 'stop'" in result["error"]
        assert result["error_code"] == ACQUISITION_FAILED
    else:
        assert result["error_code"] is None


def test_destroy_escalates_to_kill():
    proc = FakeProcess(exits_on="kill")
    mgr = manager_with(proc, None)
    assert mgr.destroy_process() is True
    assert [c for c in proc.calls if isinstance(c, str)] == [
        "signal",
        "terminate",
        "kill",
    ]


def test_destroy_keeps_and_reports_unkillable_child():
    proc = FakeProcess(exits_on="never")
    mgr = manager_with(proc, {"success": True, "error": None})
    result = mgr.stop_acquisition_reply("uuid")
    assert not result["success"] and "4242" in result["error"]
    assert result["error_code"] == ACQUISITION_FAILED
    assert mgr._process is proc  # still registered: no second process on the camera
