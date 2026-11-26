"""A stop for a session that already ended returns how it ended; transitions do not
interleave."""

import logging
import signal
import threading
import time
from datetime import datetime
from uuid import uuid4

import pytest

from rpi_camera_ensemble.acquisition.process.manager import AcquisitionProcessManager
from rpi_camera_ensemble.acquisition.process.models import (
    ACQUISITION_FAILED,
    NO_FRAMES,
    WRONG_STATE,
)
from rpi_camera_ensemble.config.acquisition import AgentState, LastSession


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


def recording_manager(reply=None, request=None):
    """A manager recording one session; `request` answers its commands."""
    uuid = str(uuid4())
    mgr = AcquisitionProcessManager(instance_name="test")
    mgr._process = ChildProcess()
    mgr._acquisition_uuid = uuid
    mgr._initialized = True
    mgr._state = AgentState.RECORDING
    mgr._session = LastSession(acquisition_uuid=uuid, started=datetime.now())
    sent = []

    def answer(command, timeout):
        sent.append(command.command)
        if request is not None:
            return request(command)
        return reply if reply is not None else {"success": True, "error": None}

    mgr._request = answer
    return mgr, uuid, sent


def test_stop_after_the_max_duration_stop_returns_its_result():
    mgr, uuid, sent = recording_manager()
    mgr._max_recording_s = 1.0
    mgr._recording_since = time.monotonic() - 2.0

    mgr._check_duration(uuid)

    assert mgr._process is None and mgr.last_session.result == "max_duration"
    reply = mgr.stop_acquisition_reply(uuid)
    assert reply == {"success": True, "error": None, "error_code": None}
    assert sent == ["stop"]  # the late stop sends nothing
    assert mgr.last_session.result == "max_duration"  # and changes nothing


def test_api_stop_after_the_max_duration_stop_is_ok():
    from types import SimpleNamespace

    from rpi_camera_ensemble.agent.agent_api_interface import AgentAPIInterface

    mgr, uuid, _ = recording_manager()
    mgr._max_recording_s = 1.0
    mgr._recording_since = time.monotonic() - 2.0
    mgr._check_duration(uuid)
    api = AgentAPIInterface(SimpleNamespace(acquisition_process_mgr=mgr))  # type: ignore[arg-type]
    response = api.acquisition_stop(uuid)  # raises AcquisitionRequestError on 409
    assert response.success and response.error_code is None


def test_stop_after_a_failed_stop_repeats_the_failure():
    reply = {"success": False, "error": "camera recorded 0 frames"}
    reply["error_code"] = NO_FRAMES
    mgr, uuid, _ = recording_manager(reply=reply)
    first = mgr.stop_acquisition_reply(uuid)
    assert first["error_code"] == NO_FRAMES
    assert mgr.stop_acquisition_reply(uuid) == first


def test_stop_for_another_uuid_after_the_session_ended_is_refused():
    mgr, uuid, _ = recording_manager()
    assert mgr.stop_acquisition_reply(uuid)["success"]
    reply = mgr.stop_acquisition_reply(str(uuid4()))
    assert reply["error_code"] == WRONG_STATE


def test_stop_after_reset_returns_the_reset_stop():
    mgr, uuid, sent = recording_manager()
    assert mgr.reset()["success"]
    assert mgr.last_session.result == "reset"
    assert mgr.stop_acquisition_reply(uuid)["success"]
    assert sent == ["stop"]


def test_max_duration_check_after_a_stop_does_nothing():
    mgr, uuid, sent = recording_manager()
    mgr._max_recording_s = 1.0
    mgr._recording_since = time.monotonic() - 2.0
    assert mgr.stop_acquisition_reply(uuid)["success"]
    mgr._check_duration(uuid)
    assert sent == ["stop"] and mgr.last_session.result == "stopped"


def _blocked_stop():
    """A manager whose child answers the stop only once `release` is set."""
    entered, release = threading.Event(), threading.Event()

    def request(command):
        entered.set()
        assert release.wait(5)
        return {"success": True, "error": None}

    mgr, uuid, sent = recording_manager(request=request)
    return mgr, uuid, sent, entered, release


def test_concurrent_stops_send_one_stop_and_both_succeed():
    mgr, uuid, sent, entered, release = _blocked_stop()
    replies = []
    threads = [
        threading.Thread(
            target=lambda: replies.append(mgr.stop_acquisition_reply(uuid))
        )
        for _ in range(2)
    ]
    for t in threads:
        t.start()
    assert entered.wait(5)
    time.sleep(0.05)  # the second stop is waiting on the lock
    release.set()
    for t in threads:
        t.join(5)
    assert sent == ["stop"]
    assert [r["success"] for r in replies] == [True, True]
    assert mgr.last_session.result == "stopped"


def test_a_signal_during_a_stop_waits_for_it_and_stops_nothing_twice():
    pytest.importorskip("uvicorn")  # the agent module needs the agent extra
    from rpi_camera_ensemble.agent.agent import Agent

    mgr, uuid, sent, entered, release = _blocked_stop()
    agent = Agent.__new__(Agent)
    agent._logger = logging.getLogger("test")
    agent._shutdown_event = threading.Event()
    agent._handling_signal = False
    agent.acquisition_process_mgr = mgr

    api_reply = []
    api = threading.Thread(
        target=lambda: api_reply.append(mgr.stop_acquisition_reply(uuid))
    )
    api.start()
    assert entered.wait(5)
    handler = threading.Thread(target=agent._handle_signal, args=(signal.SIGTERM, None))
    handler.start()
    time.sleep(0.05)
    assert not agent._shutdown_event.is_set()  # waiting for the stop in progress
    release.set()
    api.join(5)
    handler.join(5)
    assert api_reply[0]["success"] and agent._shutdown_event.is_set()
    assert sent == ["stop"] and mgr._process is None
    assert mgr.last_session.result == "stopped"


def test_dead_child_at_stop_is_reported_and_repeated():
    mgr, uuid, sent = recording_manager()
    mgr._process.alive, mgr._process.exitcode = False, -9
    first = mgr.stop_acquisition_reply(uuid)
    assert first["error_code"] == ACQUISITION_FAILED
    assert mgr.last_session.result == "died"
    assert mgr.stop_acquisition_reply(uuid) == first and sent == []
