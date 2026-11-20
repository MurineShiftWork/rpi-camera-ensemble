"""Timing rows reach the partial files during a recording and survive a crash."""

from __future__ import annotations

import sys
import time
import types
from pathlib import Path

import numpy as np

from rpi_camera_ensemble.acquisition import checkpoint
from rpi_camera_ensemble.acquisition.acquisition import Acquisition
from rpi_camera_ensemble.acquisition.checkpoint import TimingCheckpoint
from rpi_camera_ensemble.config.acquisition import (
    AcquisitionPaths,
    AcquisitionSession,
    AcquisitionSettings,
)
from rpi_camera_ensemble.config.camera.camera import (
    CameraBackend,
    CameraConfig,
    TTLParams,
)
from rpi_camera_ensemble.io.models import TTLData
from rpi_camera_ensemble.io.session import RCESession
from rpi_camera_ensemble.utils.ttl.receiver import TTLReceiver


def _acquisition(tmp_path) -> Acquisition:
    config = CameraConfig(
        backend=CameraBackend.FAKE,
        min_warmup_before_recording=0,
        preview_stream_enabled=False,
        ttl=TTLParams(out_pin=None, in_pin=None),
    )
    config.get_camera_params().framerate = 100
    session = AcquisitionSession(acquisition_path=Path("sub"), acquisition_name="s")
    paths = AcquisitionPaths(
        data_root=tmp_path,
        acquisition_path=session.acquisition_path,
        basename=session.acquisition_name,
        instance_name="cam01",
    )
    paths.ensure_dirs()
    return Acquisition(
        session=session,
        settings=AcquisitionSettings(),
        paths=paths,
        camera_config=config,
        instance_name="cam01",
    )


def test_a_crashed_recording_leaves_rows_the_reader_recovers(tmp_path, monkeypatch):
    monkeypatch.setattr(checkpoint, "CHECKPOINT_S", 0.2)
    acq = _acquisition(tmp_path)
    acq.start_recording()
    time.sleep(1.0)
    # a kill: no stop, no cleanup; only what the checkpoint wrote is on disk
    acq._checkpoint.stop()
    acq.camera._stop_ticks.set()
    assert not acq.paths.ttl_out.exists()
    rows = TTLData.from_partial(acq.paths.ttl_out_partial)
    assert len(rows.sensor_ts) >= 50

    session = RCESession.from_directory(acq.paths.base_dir)
    slot = session.agents["cam01"].ttl_out
    assert slot.recovered and len(slot.loaded.sensor_ts) == len(rows.sensor_ts)


def test_a_clean_stop_saves_the_final_file_and_removes_the_partial(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(checkpoint, "CHECKPOINT_S", 0.2)
    acq = _acquisition(tmp_path)
    acq.start_recording()
    time.sleep(0.6)
    assert acq.paths.ttl_out_partial.exists()
    assert acq.stop(acq.session.acquisition_uuid)
    assert acq.paths.ttl_out.exists() and not acq.paths.ttl_out_partial.exists()
    final = np.load(acq.paths.ttl_out)["sensor_ts"]
    session = RCESession.from_directory(acq.paths.base_dir)
    slot = session.agents["cam01"].ttl_out
    assert not slot.recovered and len(slot.loaded.sensor_ts) == len(final)


class _FakeLgpio(types.ModuleType):
    BOTH_EDGES = 3

    def __init__(self):
        super().__init__("lgpio")
        self.callbacks = []

    def gpiochip_open(self, chip):
        return 7

    def gpio_claim_input(self, h, pin):
        pass

    def gpiochip_close(self, h):
        pass

    def callback(self, h, pin, edge, func):
        self.callbacks.append(func)
        return len(self.callbacks)

    def callback_cancel(self, cb_id):
        pass


def test_ttl_in_edges_are_appended_and_read_back(tmp_path, monkeypatch):
    lgpio = _FakeLgpio()
    monkeypatch.setitem(sys.modules, "lgpio", lgpio)
    rx = TTLReceiver(pin=23, library="lgpio")
    rx.start_recording()
    partial = tmp_path / "s.rce.cam01.20260101000000.ttl_in.partial"
    cp = TimingCheckpoint([(partial, rx.edge_rows, checkpoint.TTL_IN_COLUMNS)])
    cb = lgpio.callbacks[0]
    cb(7, 23, 1, 1_000)
    cb(7, 23, 0, 2_000)
    cp.write_once()
    cb(7, 23, 1, 3_000)
    cp.write_once()
    cp.write_once()  # nothing new: nothing appended
    data = TTLData.from_partial(partial)
    assert data.kernel_ts.tolist() == [1_000, 2_000, 3_000]
    assert data.data.tolist() == [1, 0, 1]
    assert np.all(data.timestamp > 1e9)  # realtime seconds


def test_a_failing_append_is_counted_not_raised(tmp_path):
    def broken(start):
        raise OSError("disk gone")

    cp = TimingCheckpoint([(tmp_path / "x.partial", broken, 2)])
    cp.write_once()
    assert cp.errors == 1


def test_a_torn_last_row_is_dropped(tmp_path):
    path = tmp_path / "s.rce.cam01.20260101000000.ttl_out.partial"
    rows = np.arange(6, dtype="<i8").reshape(3, 2)
    path.write_bytes(rows.tobytes() + b"\0" * 8)  # half a row: the write was cut
    assert TTLData.from_partial(path).sensor_ts.tolist() == [0, 2, 4]
