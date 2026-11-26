"""`agent_state` is derived from the process and its published phase; the session
record says how it ended and whether its files were saved."""

import threading
import time
from datetime import datetime
from uuid import uuid4

import pytest

from rpi_camera_ensemble.acquisition.process.manager import AcquisitionProcessManager
from rpi_camera_ensemble.acquisition.process.models import (
    ACQUISITION_FAILED,
    NO_FRAMES,
)
from rpi_camera_ensemble.config.acquisition import LastSession, SessionResult


class ChildProcess:
    """A live child that exits on its stop signal."""

    pid = 4242

    def __init__(self):
        self.alive = True
        self.exitcode = None
        self.stop_signal = self

    def set(self):  # stop_signal.set()
        self.alive, self.exitcode = False, 0

    def is_alive(self):
        return self.alive

    def join(self, timeout=None):
        pass


def live_manager(phase="recording", reply=None, request=None):
    uuid = str(uuid4())
    mgr = AcquisitionProcessManager(instance_name="test")
    mgr._process = ChildProcess()
    mgr._acquisition_uuid = uuid
    mgr._initialized = True
    mgr._snapshot = {"running": True, "status": phase}
    mgr._snapshot_at = time.monotonic()
    mgr._session = LastSession(acquisition_uuid=uuid, started=datetime.now())

    def answer(command, timeout):
        if request is not None:
            return request(command)
        return reply if reply is not None else {"success": True, "error": None}

    mgr._request = answer
    return mgr, uuid


@pytest.mark.parametrize(
    ("phase", "state"),
    [
        ("initialized", "ready"),
        ("previewing", "previewing"),
        ("recording", "recording"),
        ("stopped", "stopping"),
        ("error", "failed"),
        (None, "ready"),
    ],
)
def test_state_follows_the_published_phase(phase, state):
    mgr, _ = live_manager(phase)
    assert mgr.get_status().agent_state == state


def test_a_camera_error_mid_recording_is_failed():
    mgr, _ = live_manager("recording")
    assert mgr.state == "recording"
    mgr._snapshot = {**mgr._snapshot, "status": "error"}  # the next heartbeat
    assert mgr.get_status().agent_state == "failed"


def test_state_without_a_process_init_dead_or_stuck():
    mgr = AcquisitionProcessManager(instance_name="test")
    assert mgr.state == "idle"
    mgr, _ = live_manager()
    mgr._initialized = False
    assert mgr.state == "initializing"
    mgr._initialized = True
    mgr._stuck = True
    assert mgr.state == "failed"
    mgr._stuck = False
    mgr._process.alive, mgr._process.exitcode = False, -9
    assert mgr.state == "failed"


def test_state_is_stopping_while_the_stop_is_in_flight():
    entered, release = threading.Event(), threading.Event()

    def request(command):
        entered.set()
        assert release.wait(5)
        return {"success": True, "error": None}

    mgr, uuid = live_manager(request=request)
    stop = threading.Thread(target=mgr.stop_acquisition_reply, args=(uuid,))
    stop.start()
    assert entered.wait(5)
    assert mgr.get_status().agent_state == "stopping"
    release.set()
    stop.join(5)
    assert mgr.get_status().agent_state == "idle"


def test_the_duration_limit_stops_a_camera_in_error():
    mgr, uuid = live_manager("error")
    mgr._max_recording_s = 1.0
    mgr._recording_since = time.monotonic() - 2.0
    mgr._check_duration(uuid)
    session = mgr.last_session
    assert (session.result, session.reason, session.saved) == (
        SessionResult.MAX_DURATION,
        "max_duration",
        True,
    )


@pytest.mark.parametrize(
    ("reply", "result", "saved"),
    [
        ({"success": True, "error": None}, SessionResult.STOPPED, True),
        (
            {"success": False, "error": "0 frames", "error_code": NO_FRAMES},
            SessionResult.FAILED,
            True,
        ),
        (
            {"success": False, "error": "camera", "error_code": ACQUISITION_FAILED},
            SessionResult.FAILED,
            False,
        ),
    ],
)
def test_stop_records_result_reason_and_saved(reply, result, saved):
    mgr, uuid = live_manager(reply=reply)
    mgr.stop_acquisition_reply(uuid, reason="shutdown")
    session = mgr.last_session
    assert (session.result, session.reason, session.saved) == (
        result,
        "shutdown",
        saved,
    )


@pytest.mark.parametrize("stop_ok", [True, False])
def test_reset_records_whether_its_stop_saved(stop_ok):
    reply = {"success": stop_ok, "error": None if stop_ok else "camera"}
    mgr, _ = live_manager(reply=reply)
    assert mgr.reset()["success"]
    session = mgr.last_session
    assert (session.result, session.reason, session.saved) == (
        SessionResult.RESET,
        "reset",
        stop_ok,
    )
    assert session.error == "reset by request"


def test_reset_of_a_dead_process_is_died_and_not_saved():
    mgr, _ = live_manager()
    mgr._process.alive, mgr._process.exitcode = False, -9
    assert mgr.reset()["success"]
    session = mgr.last_session
    assert (session.result, session.reason, session.saved) == ("died", "died", False)


def test_last_session_on_the_wire_keeps_the_old_strings():
    mgr, uuid = live_manager()
    mgr.stop_acquisition_reply(uuid)
    wire = mgr.get_status().model_dump(mode="json")["last_session"]
    assert wire["result"] == "stopped" and wire["saved"] is True
    assert wire["reason"] == "stop"
    # a record from an agent without the new fields still reads
    old = LastSession.model_validate({"result": "max_duration", "error": None})
    assert old.result == SessionResult.MAX_DURATION and old.saved is False
