"""The manager reports a dead or silent acquisition process instead of success."""

from rpi_camera_ensemble.acquisition.process.manager import AcquisitionProcessManager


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
    ok, error = mgr.start_recording()
    assert not ok and "exit code -9" in error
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
