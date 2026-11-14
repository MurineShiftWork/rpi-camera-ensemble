"""TTL-in edges keep kernel and monotonic clocks plus start/stop anchors."""

import sys
import types

import numpy as np
import pytest

from rpi_camera_ensemble.io.models import TTLData
from rpi_camera_ensemble.utils.ttl.receiver import TTLReceiver


class FakeLgpio(types.ModuleType):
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


@pytest.fixture
def lgpio(monkeypatch):
    fake = FakeLgpio()
    monkeypatch.setitem(sys.modules, "lgpio", fake)
    return fake


def test_edges_store_kernel_and_monotonic_clocks(lgpio, tmp_path):
    rx = TTLReceiver(pin=23, library="lgpio")
    rx.start_recording()
    cb = lgpio.callbacks[0]
    cb(7, 23, 1, 1_000_000_000)
    cb(7, 23, 0, 1_000_500_000)
    rx.stop_recording()
    rx.save_events(tmp_path / "ttl_in.npz")

    d = TTLData.from_npz(tmp_path / "ttl_in.npz")
    assert list(d.kernel_ts) == [1_000_000_000, 1_000_500_000]
    assert list(d.data) == [1, 0]
    assert len(d.timestamp) == len(d.monotonic_ts) == 2
    assert d.monotonic_ts[1] >= d.monotonic_ts[0] > 0
    assert str(d.kernel_ts_unit) == "ns"
    assert d.anchor_start.shape == d.anchor_stop.shape == (3,)
    assert d.anchor_start[0] > 0 and d.anchor_stop[1] >= d.anchor_start[1]


def test_old_file_without_new_columns_loads(tmp_path):
    np.savez(
        tmp_path / "ttl_in",
        timestamp=np.array([1.0]),
        data=np.array([1], dtype=np.uint8),
    )
    d = TTLData.from_npz(tmp_path / "ttl_in.npz")
    assert len(d) == 1 and d.kernel_ts is None and d.anchor_start is None


def test_csv_save_still_two_columns(lgpio, tmp_path):
    rx = TTLReceiver(pin=23, library="lgpio")
    rx.start_recording()
    lgpio.callbacks[0](7, 23, 1, 5)
    rx.stop_recording()
    rx.save_events(tmp_path / "ttl_in", fmt="csv")
    lines = (tmp_path / "ttl_in.csv").read_text().splitlines()
    assert lines[0] == "timestamp,data" and len(lines) == 2


def test_npz_save_is_atomic(lgpio, tmp_path, monkeypatch):
    rx = TTLReceiver(pin=23, library="lgpio")
    rx.start_recording()
    lgpio.callbacks[0](7, 23, 1, 5)
    rx.stop_recording()

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(np, "savez", fail)
    with pytest.raises(OSError):
        rx.save_events(tmp_path / "ttl_in.npz")
    assert list(tmp_path.iterdir()) == []
