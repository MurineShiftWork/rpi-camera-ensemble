"""Signals end an acquisition through a proper stop, never by killing the child."""

import logging
import multiprocessing as mp
import queue
import signal
import threading

import pytest

from rpi_camera_ensemble.acquisition.process.models import AcquisitionCommand
from rpi_camera_ensemble.acquisition.process.process import AcquisitionProcess


def make_process():
    return AcquisitionProcess(
        instance_name="t",
        acquisition_request=None,
        acquisition_paths=None,
        command_queue=mp.Queue(),
        response_queue=mp.Queue(),
        log_queue=mp.Queue(),
    )


def test_child_ignores_signals_and_always_shuts_down(monkeypatch):
    installed = {}
    monkeypatch.setattr(
        signal, "signal", lambda sig, handler: installed.__setitem__(sig, handler)
    )
    proc = make_process()
    calls = []

    def setup_logging():
        proc.logger = logging.getLogger("test")

    def interrupted(**params):
        calls.append("interrupted")
        proc.stop_signal.set()
        raise KeyboardInterrupt  # what Ctrl-C would raise without SIG_IGN

    monkeypatch.setattr(proc, "setup_process_logging", setup_logging)
    monkeypatch.setattr(proc, "on_start", lambda: None)
    monkeypatch.setattr(proc, "on_shutdown", lambda: calls.append("shutdown"))
    proc.setup_handlers = lambda: setattr(
        proc, "command_handlers", {"stop": interrupted}
    )
    proc.command_queue = queue.Queue()
    proc.command_queue.put(AcquisitionCommand(command="stop").model_dump_json())

    proc.run()

    assert installed == {signal.SIGINT: signal.SIG_IGN, signal.SIGTERM: signal.SIG_IGN}
    assert calls == ["interrupted", "shutdown"]


class FakeManager:
    def __init__(self, running=True, uuid="abc"):
        self.is_running = running
        self.uuid = uuid
        self.calls = []

    def get_acquisition_uuid(self):
        return self.uuid

    def stop_acquisition(self, acquisition_uuid, reason="stop"):
        assert reason == "shutdown"
        self.calls.append(("stop", acquisition_uuid))
        return True, None

    def destroy_process(self):
        self.calls.append("destroy")
        return False


def make_agent(mgr):
    pytest.importorskip("uvicorn")  # the agent module needs the agent extra
    from rpi_camera_ensemble.agent.agent import Agent

    agent = Agent.__new__(Agent)
    agent._logger = logging.getLogger("test")
    agent._shutdown_event = threading.Event()
    agent._handling_signal = False
    agent.acquisition_process_mgr = mgr
    return agent


def test_signal_stops_running_acquisition_before_destroy():
    mgr = FakeManager()
    agent = make_agent(mgr)
    agent._handle_signal(signal.SIGTERM, None)
    assert mgr.calls == [("stop", "abc"), "destroy"]
    assert agent._shutdown_event.is_set()
    agent._handle_signal(signal.SIGTERM, None)  # repeated signal: no second stop
    assert mgr.calls == [("stop", "abc"), "destroy"]


def test_signal_without_acquisition_or_uuid_only_destroys():
    for mgr in (FakeManager(running=False), FakeManager(uuid=None)):
        agent = make_agent(mgr)
        agent._handle_signal(signal.SIGINT, None)
        assert mgr.calls == ["destroy"] and agent._shutdown_event.is_set()
