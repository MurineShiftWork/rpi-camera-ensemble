import contextlib
import logging
import time
from abc import ABC, abstractmethod
from collections import deque
from typing import Any

from rpi_camera_ensemble.config.camera.camera import TTLLibrary
from rpi_camera_ensemble.utils.ttl.mixin import TTLDataMixin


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


class PigpioTTLReceiver(TTLDataMixin, TTLReceiverBase):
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
        logging.debug("PigpioTTLReceiver set up")

    def _edge_callback(self, gpio: int, level: int, tick: int) -> None:
        if level != 2:
            timestamp = time.time()
            self.events.append((timestamp, level))

    def start_recording(self) -> None:
        if not self._recording:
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


class LgpioTTLReceiver(TTLDataMixin, TTLReceiverBase):
    """lgpio implementation: chardev-based, works on RPi 4 and RPi 5."""

    def _setup(self) -> None:
        import lgpio

        self._lgpio = lgpio
        chip = self.kwargs.get("gpiochip", 0)
        self._h = lgpio.gpiochip_open(chip)
        lgpio.gpio_claim_input(self._h, self.pin)
        self._cb_id: int | None = None

    def _edge_callback(self, chip: int, gpio: int, level: int, timestamp: int) -> None:
        ts = time.time()
        self.events.append((ts, level))

    def start_recording(self) -> None:
        if not self._recording:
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
