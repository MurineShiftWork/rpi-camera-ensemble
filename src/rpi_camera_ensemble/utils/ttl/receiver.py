import contextlib
import itertools
import logging
import time
from abc import ABC, abstractmethod
from collections import deque
from pathlib import Path
from typing import Any

import numpy as np

from rpi_camera_ensemble.config.camera.camera import TTLLibrary
from rpi_camera_ensemble.utils.atomic import atomic_savez
from rpi_camera_ensemble.utils.ttl.mixin import (
    SaveFormat,
    TTLDataMixin,
    _resolve_filepath,
)


def clock_anchor() -> tuple[int, int, int]:
    """Read (realtime, monotonic, boottime) in ns back to back.

    Pairs taken at start and stop let a reader map the monotonic/kernel clocks onto
    wall time and detect an NTP step or slew in between. Boottime is -1 where the
    platform lacks ``CLOCK_BOOTTIME``.
    """
    realtime = time.time_ns()
    monotonic = time.monotonic_ns()
    clock_boottime = getattr(time, "CLOCK_BOOTTIME", None)
    boottime = time.clock_gettime_ns(clock_boottime) if clock_boottime else -1
    return realtime, monotonic, boottime


class TTLReceiverBase(ABC):
    """Abstract base for TTL receiver implementations"""

    metadata_attrs: list[str] = ["pin", "library_name"]

    def __init__(self, pin: int, **kwargs: Any) -> None:
        self.pin: int = pin
        self.library_name: str = self.__class__.__name__.replace(
            "TTLReceiver", ""
        ).lower()

        # kwargs included for extensibility, e.g. with other libraries
        self.kwargs: dict[str, Any] = kwargs

        self.events: deque[tuple[float, int]] = deque()
        # Per-edge (kernel timestamp, monotonic_ns), appended before ``events``.
        self._edge_clocks: deque[tuple[int, int]] = deque()
        self.anchor_start: tuple[int, int, int] | None = None
        self.anchor_stop: tuple[int, int, int] | None = None
        self.kernel_ts_unit: str = "ns"
        self._recording: bool = False
        self._setup()
        logging.debug("TTLReceiverBase instantiated")

    @abstractmethod
    def _setup(self) -> None:
        """Initialize library-specific resources"""
        pass

    @abstractmethod
    def start_recording(self) -> None:
        """Start TTL edge detection"""
        pass

    @abstractmethod
    def stop_recording(self) -> None:
        """Stop TTL edge detection and cleanup"""
        pass

    @abstractmethod
    def close(self) -> None:
        """Clean up library-specific resources"""
        pass

    def __del__(self) -> None:
        """Exception-tolerant cleanup"""
        self.close()

    def get_events(self) -> list[tuple[float, int]]:
        """Return recorded events as list of (timestamp, level) tuples"""
        return list(self.events)

    def is_recording(self) -> bool:
        """Check if currently recording"""
        return self._recording

    def _record_edge(self, level: int, kernel_ts: int) -> None:
        mono = time.monotonic_ns()
        self._edge_clocks.append((int(kernel_ts), mono))
        self.events.append((time.time(), level))

    def edge_rows(self, start: int) -> np.ndarray:
        """Edges from ``start`` on as (n, 4) int64 rows of (kernel_ts, monotonic_ts,
        level, realtime_ns); readable from another thread while recording."""
        n = min(len(self.events), len(self._edge_clocks))
        if start >= n:
            return np.empty((0, 4), dtype=np.int64)
        events = list(itertools.islice(self.events, start, n))
        clocks = list(itertools.islice(self._edge_clocks, start, n))
        return np.array(
            [
                (c[0], c[1], e[1], int(e[0] * 1e9))
                for e, c in zip(events, clocks, strict=True)
            ],
            dtype=np.int64,
        ).reshape(-1, 4)

    def save_events(
        self,
        filepath: str | Path,
        fmt: SaveFormat | str = SaveFormat.NPZ,
    ) -> None:
        """Save edges; npz also carries kernel/monotonic clocks and anchors.

        ``timestamp``/``data`` keep their meaning (realtime s, level). Added arrays:
        ``kernel_ts`` (lgpio edge time in ns, or pigpio tick in us, see
        ``kernel_ts_unit``), ``monotonic_ts`` (ns at callback time) and
        ``anchor_start``/``anchor_stop`` (realtime_ns, monotonic_ns, boottime_ns).

        Clock domain of ``kernel_ts``: lgpio takes it from the GPIO character
        device, whose line events default to ``CLOCK_MONOTONIC`` in the gpio-cdev
        v2 ABI, so it is expected to share the domain of ``monotonic_ts`` (to be
        confirmed on hardware). pigpio ticks are a 32-bit microsecond counter
        that wraps about every 72 min; they are stored as received, not unwrapped.
        """
        fmt_ = SaveFormat(f".{str(fmt).lower().lstrip('.')}")
        if fmt_ != SaveFormat.NPZ:
            TTLDataMixin.save_events(self, filepath, fmt_)  # type: ignore[arg-type]
            return
        path = _resolve_filepath(Path(filepath), fmt_)
        if path.exists():
            raise FileExistsError(f"File already exists: {path}")
        events = list(self.events)
        clocks = list(self._edge_clocks)
        n = min(len(events), len(clocks))
        no_anchor = (-1, -1, -1)
        atomic_savez(
            path,
            timestamp=np.array([e[0] for e in events[:n]], dtype=float),
            data=np.array([e[1] for e in events[:n]], dtype=np.uint8),
            kernel_ts=np.array([c[0] for c in clocks[:n]], dtype=np.int64),
            monotonic_ts=np.array([c[1] for c in clocks[:n]], dtype=np.int64),
            kernel_ts_unit=np.array(self.kernel_ts_unit),
            anchor_start=np.array(self.anchor_start or no_anchor, dtype=np.int64),
            anchor_stop=np.array(self.anchor_stop or no_anchor, dtype=np.int64),
        )
        logging.info(f"Saved {n} events to {path}")


class PigpioTTLReceiver(TTLReceiverBase, TTLDataMixin):
    """pigpio implementation with callback-based edge detection"""

    def _setup(self) -> None:
        import pigpio

        self.pigpio = pigpio
        self.pi = pigpio.pi()
        if not self.pi.connected:
            raise RuntimeError("pigpiod not running")

        self.pi.set_mode(self.pin, pigpio.INPUT)
        pull_mode = self.kwargs.get("pull", "off")
        if pull_mode == "up":
            self.pi.set_pull_up_down(self.pin, pigpio.PUD_UP)
        elif pull_mode == "down":
            self.pi.set_pull_up_down(self.pin, pigpio.PUD_DOWN)
        else:
            self.pi.set_pull_up_down(self.pin, pigpio.PUD_OFF)

        self.callback: Any = None
        # pigpio tick: 32-bit us counter, wraps about every 72 min, not unwrapped
        self.kernel_ts_unit = "us"
        logging.debug("PigpioTTLReceiver set up")

    def _edge_callback(self, gpio: int, level: int, tick: int) -> None:
        if level != 2:
            self._record_edge(level, tick)

    def start_recording(self) -> None:
        if not self._recording:
            self.anchor_start = clock_anchor()
            self.callback = self.pi.callback(
                self.pin, self.pigpio.EITHER_EDGE, self._edge_callback
            )
            self._recording = True
            logging.info("Starting TTL edge detection")

    def stop_recording(self) -> None:
        if self._recording:
            if self.callback:
                self.callback.cancel()
                self.callback = None
            self._recording = False
            self.anchor_stop = clock_anchor()
            logging.info("Stopping TTL edge detection")

    def close(self) -> None:
        cb = getattr(self, "callback", None)
        if cb is not None:
            with contextlib.suppress(Exception):
                cb.cancel()

        pi = getattr(self, "pi", None)
        if pi is not None:
            with contextlib.suppress(Exception):
                pi.stop()


class LgpioTTLReceiver(TTLReceiverBase, TTLDataMixin):
    """lgpio implementation: chardev-based, works on RPi 4 and RPi 5."""

    def _setup(self) -> None:
        import lgpio

        self._lgpio = lgpio
        chip = self.kwargs.get("gpiochip", 0)
        self._h = lgpio.gpiochip_open(chip)
        # lgpio delivers callbacks only for a line claimed for alerts with its edge
        # flags; a line claimed with gpio_claim_input never reports an edge.
        lgpio.gpio_claim_alert(self._h, self.pin, lgpio.BOTH_EDGES, self._line_flags())
        self._cb_id: int | None = None

    def _line_flags(self) -> int:
        pull_mode = self.kwargs.get("pull", "off")
        if pull_mode == "up":
            return int(self._lgpio.SET_PULL_UP)
        if pull_mode == "down":
            return int(self._lgpio.SET_PULL_DOWN)
        return 0

    def _edge_callback(self, chip: int, gpio: int, level: int, timestamp: int) -> None:
        # timestamp: ns from the gpio chardev line event, CLOCK_MONOTONIC by
        # default in gpio-cdev v2 (expected monotonic; to be confirmed on hardware)
        self._record_edge(level, timestamp)

    def start_recording(self) -> None:
        if not self._recording:
            self.anchor_start = clock_anchor()
            self._cb_id = self._lgpio.callback(
                self._h, self.pin, self._lgpio.BOTH_EDGES, self._edge_callback
            )
            self._recording = True

    def stop_recording(self) -> None:
        if self._recording:
            if self._cb_id is not None:
                with contextlib.suppress(Exception):
                    self._lgpio.callback_cancel(self._cb_id)
                self._cb_id = None
            self._recording = False
            self.anchor_stop = clock_anchor()

    def close(self) -> None:
        self.stop_recording()
        h = getattr(self, "_h", None)
        if h is not None:
            with contextlib.suppress(Exception):
                self._lgpio.gpiochip_close(h)
            self._h = None


class TTLReceiver:
    """Factory: returns ``LgpioTTLReceiver`` or ``PigpioTTLReceiver`` per ``library``.

    Args:
        pin: GPIO pin number to monitor for incoming edges.
        library: ``"lgpio"`` (recommended) or ``"pigpio"`` (legacy).
        **kwargs: Passed through to the backend - use ``gpiochip`` for RPi 5.
    """

    _IMPLEMENTATIONS: dict[str | TTLLibrary, type[TTLReceiverBase]] = {
        "lgpio": LgpioTTLReceiver,
        TTLLibrary.LGPIO: LgpioTTLReceiver,
        "pigpio": PigpioTTLReceiver,
        TTLLibrary.PIGPIO: PigpioTTLReceiver,
    }

    def __new__(cls, pin: int, library: str, **kwargs: Any) -> TTLReceiverBase:
        if library not in cls._IMPLEMENTATIONS:
            raise ValueError(f"Unknown library: {library}")

        try:
            return cls._IMPLEMENTATIONS[library](pin, **kwargs)
        except Exception as e:
            raise ImportError(f"Library '{library}' not available: {e}") from e
