"""The manager reports a dead or silent acquisition process instead of success."""

from rpi_camera_ensemble.acquisition.process.manager import AcquisitionProcessManager
from rpi_camera_ensemble.acquisition.process.models import (
    ACQUISITION_FAILED,
    WRONG_STATE,
)


class DeadProcess:
    exitcode = -9

    def is_alive(self):
        return False

    class stop_signal:  # noqa: N801
        @staticmethod
        def set():
            pass

    def join(self, timeout=None):
        pass


def manager_with(process):
    mgr = AcquisitionProcessManager(instance_name="test")
    mgr._process = process
    return mgr


def test_dead_process_reported_in_status_and_stop():
    mgr = manager_with(DeadProcess())
    status = mgr.get_status()
    assert status.running is False
    assert "exit code -9" in status.response_error
    reply = mgr.start_recording()
    assert not reply["success"] and "exit code -9" in reply["error"]
    assert reply["error_code"] == ACQUISITION_FAILED
    ok, error = mgr.stop_acquisition("some-uuid")
    assert not ok and "exited unexpectedly" in error
    assert mgr._process is None  # cleaned up


def test_no_process():
    mgr = manager_with(None)
    assert mgr.get_status().running is False
    assert mgr.stop_acquisition("x") == (False, "no acquisition process")


def test_each_acquisition_process_has_its_own_stop_signal():
    import multiprocessing as mp

    from rpi_camera_ensemble.acquisition.process.process import AcquisitionProcess

    def make():
        return AcquisitionProcess(
            instance_name="t",
            acquisition_request=None,
            acquisition_paths=None,
            command_queue=mp.Queue(),
            response_queue=mp.Queue(),
            log_queue=mp.Queue(),
        )

    first = make()
    first.stop_signal.set()  # what stop and destroy_process do
    assert not make().stop_signal.is_set()


class LiveProcess:
    exitcode: int | None = None
    stop_signal = DeadProcess.stop_signal

    def is_alive(self):
        return True

    def join(self, timeout=None):
        pass


def _request(acquisition_uuid):
    from types import SimpleNamespace

    return SimpleNamespace(session=SimpleNamespace(acquisition_uuid=acquisition_uuid))


def test_init_with_the_live_uuid_keeps_the_acquisition():
    process = LiveProcess()
    mgr = manager_with(process)
    mgr._acquisition_uuid = "11111111-1111-1111-1111-111111111111"
    mgr._initialized = True

    reply = mgr.create_process(
        _request("11111111-1111-1111-1111-111111111111"), acquisition_paths=None
    )
    assert reply["success"] and reply["error_code"] is None
    assert mgr._process is process


def test_init_with_another_uuid_is_refused():
    process = LiveProcess()
    mgr = manager_with(process)
    mgr._acquisition_uuid = "11111111-1111-1111-1111-111111111111"
    mgr._initialized = True

    reply = mgr.create_process(
        _request("22222222-2222-2222-2222-222222222222"), acquisition_paths=None
    )
    assert not reply["success"] and "already exists" in reply["error"]
    assert reply["error_code"] == WRONG_STATE
    assert mgr._process is process


def test_init_with_the_uuid_of_an_init_in_progress_is_refused():
    mgr = manager_with(LiveProcess())
    mgr._acquisition_uuid = "11111111-1111-1111-1111-111111111111"
    mgr._initialized = False

    reply = mgr.create_process(
        _request("11111111-1111-1111-1111-111111111111"), acquisition_paths=None
    )
    assert not reply["success"] and reply["error_code"] == WRONG_STATE


def test_repeated_init_skips_disk_check_and_paths():
    from types import SimpleNamespace

    from rpi_camera_ensemble.agent.agent_api_interface import AgentAPIInterface

    mgr = manager_with(LiveProcess())
    mgr._acquisition_uuid = "11111111-1111-1111-1111-111111111111"
    mgr._initialized = True

    def unexpected(**kwargs):
        raise AssertionError("not called for the live acquisition")

    agent = SimpleNamespace(
        acquisition_process_mgr=mgr,
        has_sufficient_disk_space=unexpected,
        create_acquisition_paths=unexpected,
    )
    reply = AgentAPIInterface(agent).acquisition_init(  # type: ignore[arg-type]
        _request("11111111-1111-1111-1111-111111111111")
    )
    assert reply.success is True


# Request ids and status heartbeats


def test_a_late_reply_to_an_earlier_command_is_dropped():
    import queue

    from rpi_camera_ensemble.acquisition.process.models import AcquisitionCommand

    mgr = manager_with(LiveProcess())
    mgr._command_queue = queue.Queue()
    mgr._response_queue = queue.Queue()
    command = AcquisitionCommand(command="start_recording")
    # the reply to a preview that timed out arrives first
    mgr._response_queue.put({"success": False, "request_id": "earlier"})
    mgr._response_queue.put(
        {
            "success": True,
            "request_id": command.request_id,
            "status": {"running": True, "status": "recording"},
        }
    )
    reply = mgr._request(command, timeout=1)
    assert reply["success"] is True and "status" not in reply
    assert mgr.get_status().status == "recording"  # the reply's status


def test_only_late_replies_time_out():
    import queue

    from rpi_camera_ensemble.acquisition.process.models import AcquisitionCommand

    mgr = manager_with(LiveProcess())
    mgr._command_queue = queue.Queue()
    mgr._response_queue = queue.Queue()
    mgr._response_queue.put({"success": True, "request_id": "earlier"})
    assert mgr._request(AcquisitionCommand(command="stop"), timeout=0.2) is None


def test_status_is_the_latest_heartbeat_without_asking_the_process():
    import time

    mgr = manager_with(LiveProcess())
    mgr._snapshot = {"running": True, "status": "recording"}
    mgr._snapshot_at = time.monotonic() - 0.2
    status = mgr.get_status()
    assert status.status == "recording" and status.response_error is None
    assert 0.2 <= status.heartbeat_age_s < 1


def test_an_old_heartbeat_is_reported_as_not_responding():
    import time

    from rpi_camera_ensemble.acquisition.process.manager import HEARTBEAT_STALE_S

    mgr = manager_with(LiveProcess())
    mgr._snapshot = {"running": True, "status": "recording"}
    mgr._snapshot_at = time.monotonic() - HEARTBEAT_STALE_S - 1
    status = mgr.get_status()
    assert status.status == "recording"  # the last one known
    assert "not responding" in status.response_error


def test_no_heartbeat_yet_while_initialising():
    mgr = manager_with(LiveProcess())
    mgr._acquisition_uuid = "11111111-1111-1111-1111-111111111111"
    status = mgr.get_status()
    assert status.running and "no status" in status.response_error
    assert str(status.acquisition_uuid) == mgr._acquisition_uuid
