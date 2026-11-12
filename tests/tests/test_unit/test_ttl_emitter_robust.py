"""The frame-pulse emitter never raises into the camera thread; stalls are reported."""

import sys
import time
import types

import numpy as np
import pytest

from rpi_camera_ensemble.utils.ttl.emitter import TTLEmitter


class FakeLgpio(types.ModuleType):
    TX_PWM = 0

    class error(Exception):  # noqa: N801, N818 - mirrors lgpio.error
        pass

    def __init__(self):
        super().__init__("lgpio")
        self.room = 10
        self.fail = False
        self.writes: list[int] = []
        self.pulses = 0

    def gpiochip_open(self, chip):
        return 7

    def gpio_claim_output(self, h, pin):
        pass

    def gpiochip_close(self, h):
        pass

    def tx_room(self, h, pin, kind):
        return self.room

    def tx_pulse(self, h, pin, on, off, offset, cycles):
        if self.fail:
            raise self.error("TX queue full")
        self.pulses += 1

    def gpio_write(self, h, pin, level):
        self.writes.append(level)


@pytest.fixture
def lgpio(monkeypatch):
    fake = FakeLgpio()
    monkeypatch.setitem(sys.modules, "lgpio", fake)
    return fake


def test_queue_full_and_errors_are_dropped_not_raised(lgpio, tmp_path):
    em = TTLEmitter(pin=25, duration_us=1000, library="lgpio")
    em.emit()
    lgpio.room = 0
    em.emit()  # no room: dropped before queueing
    lgpio.room, lgpio.fail = 10, True
    em.emit()  # lgpio.error: dropped
    assert lgpio.pulses == 1
    assert em.dropped == 2 and "TX queue full" in em.last_error
    assert [code for _, code in em.get_events()] == [1, 0, 0]
    em.save_events(tmp_path / "emitter")  # numeric codes save as uint8
    assert np.load(tmp_path / "emitter.npz")["data"].tolist() == [1, 0, 0]


def test_direct_mode_writes_the_pin_without_the_queue(lgpio):
    em = TTLEmitter(pin=25, duration_us=200, library="lgpio", out_mode="direct")
    lgpio.room = 0  # irrelevant in direct mode
    t0 = time.perf_counter_ns()
    em.emit()
    assert time.perf_counter_ns() - t0 >= 200_000
    assert lgpio.writes == [1, 0] and lgpio.pulses == 0 and em.dropped == 0


class StubCamera:
    def __init__(self, frames, last_ns, recording=True, **gaps):
        self._stats = {"frames": frames, "last_ns": last_ns, **gaps}
        self.is_recording = recording
        self.last_error = None
        self.status = "recording" if recording else "stopped"

    def frame_stats(self):
        return self._stats


def make_acquisition(camera, emitter=None, started_ns=None):
    from rpi_camera_ensemble.acquisition.acquisition import Acquisition

    acq = Acquisition.__new__(Acquisition)
    acq.camera = camera
    acq.ttl_emitter = emitter
    acq.frame_callback_errors = 0
    acq.frame_callback_error = None
    acq._recording_started_ns = started_ns
    return acq


def test_watchdog_flags_stalled_frames_and_drops(lgpio):
    now = time.monotonic_ns()
    acq = make_acquisition(StubCamera(500, now - 5_000_000_000))
    info, problems = acq._frame_watchdog()
    assert info.frames == 500 and info.seconds_since_last_frame >= 5
    assert problems == ["no new frames for 5.0 s"]

    em = TTLEmitter(pin=25, duration_us=1000, library="lgpio")
    lgpio.room = 0
    em.emit()
    acq = make_acquisition(StubCamera(10, now), emitter=em)
    info, problems = acq._frame_watchdog()
    assert info.ttl_out_dropped == 1
    assert problems == ["1 TTL pulses dropped (RuntimeError: TX queue full)"]


def test_watchdog_flags_no_first_frame_and_ignores_stopped():
    now = time.monotonic_ns()
    acq = make_acquisition(StubCamera(0, None), started_ns=now - 3_000_000_000)
    assert acq._frame_watchdog()[1] == ["no new frames for 3.0 s"]
    acq = make_acquisition(StubCamera(10, now - 9_000_000_000, recording=False))
    assert acq._frame_watchdog()[1] == []


def test_watchdog_keeps_a_past_stall_visible():
    now = time.monotonic_ns()
    cam = StubCamera(900, now, max_gap_ms=12000.0, gaps=1, frames_missed=2399)
    info, problems = make_acquisition(cam)._frame_watchdog()
    assert info.max_frame_gap_ms == 12000.0 and info.frames_missed == 2399
    assert problems == ["frames stalled for 12.0 s (1 gaps, ~2399 frames missed)"]
    cam = StubCamera(900, now, max_gap_ms=55.0, gaps=3, frames_missed=19)
    assert make_acquisition(cam)._frame_watchdog()[1] == []  # short gaps: info only
