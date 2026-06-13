import contextlib
import logging
import time
from abc import ABC, abstractmethod
from collections import deque
from typing import Any

from rpi_camera_ensemble.config.camera.camera import TTLLibrary
from rpi_camera_ensemble.utils.ttl.mixin import TTLDataMixin


class TTLEmitterBase(ABC):
    """Abstract base for TTL emitter implementations"""

    metadata_attrs: list[str] = ["pin", "duration_us", "library_name"]

    def __init__(self, pin: int, duration_us: int, **kwargs: Any) -> None:
        self.pin: int = pin
        self.duration_us: int = duration_us
        self.library_name: str = self.__class__.__name__.replace(
            "TTLEmitter", ""
        ).lower()

        # kwargs included for extensibility, e.g. with other libraries
        self.kwargs: dict[str, Any] = kwargs

        self.events: deque[tuple[float, str]] = deque()
        self._setup()
        logging.debug("TTLEmitterBase instantiated")

    @abstractmethod
    def _setup(self) -> None:
        """Initialize library-specific resources"""
        pass

    @abstractmethod
    def _emit(self) -> None:
        """Send TTL pulse - must be non-blocking"""
        pass

    @abstractmethod
    def close(self) -> None:
        """Clean up library-specific resources"""
        pass

    def __del__(self) -> None:
        """Exception-tolerant cleanup"""
        self.close()

    def emit(self) -> None:
        """Send TTL pulse and record timestamp"""
        timestamp = time.time()
        self._emit()
        self.events.append((timestamp, "trigger"))

    def get_events(self) -> list[tuple[float, str]]:
        """Return recorded events as list of (timestamp, data) tuples"""
        return list(self.events)


class PigpioTTLEmitter(TTLDataMixin, TTLEmitterBase):
    """pigpio implementation with pre-built waveform"""

    def _setup(self) -> None:
        import pigpio

        self.pigpio = pigpio
        self.pi = pigpio.pi()
        self.pi.wave_tx_stop()
        self.pi.wave_clear()
        self.pi.set_mode(self.pin, pigpio.OUTPUT)

        wf = []
        wf.append(pigpio.pulse(1 << self.pin, 0, self.duration_us))
        wf.append(pigpio.pulse(0, 1 << self.pin, 0))
        self.pi.wave_add_generic(wf)
        self.wid: int = self.pi.wave_create()
        logging.debug("PigpioTTLEmitter set up")

    def _emit(self) -> None:
        self.pi.wave_send_once(self.wid)

    def close(self) -> None:
        if getattr(self, "pi", None) is None:
            return

        with contextlib.suppress(Exception):
            self.pi.wave_tx_stop()
            self.pi.wave_clear()
            self.pi.stop()


class LgpioTTLEmitter(TTLDataMixin, TTLEmitterBase):
    """lgpio implementation: chardev-based, works on RPi 4 and RPi 5."""

    def _setup(self) -> None:
        import lgpio

        self._lgpio = lgpio
        chip = self.kwargs.get("gpiochip", 0)
        self._h = lgpio.gpiochip_open(chip)
        lgpio.gpio_claim_output(self._h, self.pin)

    def _emit(self) -> None:
        self._lgpio.tx_pulse(self._h, self.pin, self.duration_us, 0, 0, 1)

    def close(self) -> None:
        h = getattr(self, "_h", None)
        if h is not None:
            with contextlib.suppress(Exception):
                self._lgpio.gpiochip_close(h)
            self._h = None


class TTLEmitter:
    """Factory: returns ``LgpioTTLEmitter`` or ``PigpioTTLEmitter`` per ``library``.

    Args:
        pin: GPIO pin number for the TTL output.
        duration_us: Pulse width in microseconds.
        library: ``"lgpio"`` (recommended) or ``"pigpio"`` (legacy).
        **kwargs: Passed through to the backend - use ``gpiochip`` for RPi 5.
    """

    _IMPLEMENTATIONS: dict[TTLLibrary | str, type[TTLEmitterBase]] = {
        "lgpio": LgpioTTLEmitter,
        TTLLibrary.LGPIO: LgpioTTLEmitter,
        "pigpio": PigpioTTLEmitter,
        TTLLibrary.PIGPIO: PigpioTTLEmitter,
    }

    def __new__(
        cls, pin: int, duration_us: int, library: str, **kwargs: Any
    ) -> TTLEmitterBase:
        if library not in cls._IMPLEMENTATIONS:
            raise ValueError(f"Unknown library: {library}")

        try:
            logging.info(
                f"Instantiating TTLEmitter on pin #{pin} ({duration_us}us pulses) "
                f"with '{library}'"
            )
            return cls._IMPLEMENTATIONS[library](pin, duration_us, **kwargs)
        except ImportError as e:
            raise ImportError(f"Library '{library}' not available: {e}") from e
