from enum import StrEnum
from typing import Self

from pydantic import Field, model_validator

from rpi_camera_ensemble.config._mixin import ConfigMixin, StrictModel
from rpi_camera_ensemble.config.camera.picamera2_impl import Picamera2Params


class TTLLibrary(StrEnum):
    LGPIO = "lgpio"
    PIGPIO = "pigpio"  # deprecated: unmaintained, broken on RPi 5


class TTLOutMode(StrEnum):
    """How the frame pulse is produced.

    ``queue``: lgpio's TX thread times the pulse (non-blocking; the queue can fill at
    high frame rates). ``direct``: the frame callback drives the pin high, busy-waits
    the pulse width and drives it low (no queue; blocks the camera thread for the
    pulse width).
    """

    QUEUE = "queue"
    DIRECT = "direct"


class CameraBackend(StrEnum):
    PICAMERA2 = "picamera2"


class CameraStatus(StrEnum):
    UNINITIALIZED = "uninitialized"
    INITIALIZED = "initialized"
    PREVIEWING = "previewing"
    RECORDING = "recording"
    STOPPED = "stopped"
    ERROR = "error"


class TTLParams(StrictModel):
    """GPIO pin and timing settings for TTL frame-sync pulses.

    ``out_pin`` emits a pulse on every encoded frame; ``in_pin`` records edge
    timestamps from an external trigger source. Set ``gpiochip=4`` on RPi 5
    (RP1 southbridge) and ``gpiochip=0`` on RPi 4.
    """

    library: TTLLibrary = TTLLibrary.LGPIO
    gpiochip: int = Field(default=0, ge=0)  # RPi 4: 0, RPi 5: 4
    out_pin: int | None = Field(default=25, ge=1, le=40)
    in_pin: int | None = Field(default=23, ge=1, le=40)
    out_duration_us: int = Field(default=1000, ge=1, le=100000)
    out_mode: TTLOutMode = TTLOutMode.QUEUE


class CameraConfig(ConfigMixin, StrictModel):
    """Camera backend selection, warmup policy, and TTL sync settings for one agent.

    The instance name is supplied by the ``agents`` dict key in
    ``EnsembleAcquisitionConfig``. Defaults to ``picamera2`` backend with
    auto-created ``Picamera2Params``.
    """

    description: str = ""

    # Control settings
    min_warmup_before_recording: float | None = Field(default=2.0, ge=0)
    freeze_camera_controls_before_recording: bool = True
    preview_stream_enabled: bool = True

    # Camera backend
    backend: CameraBackend = CameraBackend.PICAMERA2

    # Backend-specific parameters
    picamera2: Picamera2Params | None = None

    # TTL
    ttl: TTLParams = Field(default_factory=TTLParams)

    @model_validator(mode="after")
    def ensure_backend_params(self) -> Self:
        """Auto-create backend params if not provided."""
        if self.backend == CameraBackend.PICAMERA2 and self.picamera2 is None:
            self.picamera2 = Picamera2Params()

        # Add other backends here in the future:
        # elif self.backend == CameraBackend.PICAMERA and self.picamera is None:
        #     self.picamera = PiCameraParams()

        return self

    def get_camera_params(self) -> Picamera2Params:
        """Get camera parameters for selected backend."""
        if self.backend == CameraBackend.PICAMERA2:
            # After validation, this is guaranteed to exist
            assert self.picamera2 is not None
            return self.picamera2
        else:
            raise ValueError(f"Unknown backend: {self.backend}")
