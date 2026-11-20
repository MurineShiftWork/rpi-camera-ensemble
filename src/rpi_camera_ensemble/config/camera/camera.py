from enum import StrEnum
from typing import Annotated, Final, Literal, Self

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
    # Frames from a timer instead of a sensor, with the picamera2 settings (frame rate,
    # bitrate): runs the agent and conductor without a camera, e.g. in CI.
    FAKE = "fake"


class CameraStatus(StrEnum):
    UNINITIALIZED = "uninitialized"
    INITIALIZED = "initialized"
    PREVIEWING = "previewing"
    RECORDING = "recording"
    STOPPED = "stopped"
    ERROR = "error"


# A camera config field with this value takes the agent's hardware setting
# (`AgentConfig.hardware`, rendered on each Pi by the deploy).
FROM_AGENT: Final = "agent"

# BCM GPIO number (the header carries GPIO 0 to 27), not the physical pin number.
BcmPin = Annotated[int, Field(ge=0, le=27)]


class TTLParams(StrictModel):
    """GPIO pin and timing settings for TTL frame-sync pulses.

    ``out_pin`` emits a pulse on every encoded frame; ``in_pin`` records edge
    timestamps from an external trigger source; ``None`` disables either. Pins are
    BCM GPIO numbers. ``library``, ``gpiochip`` and the pins default to ``"agent"``:
    the agent's hardware settings, which know the Pi model. Any other value overrides
    them. ``gpiochip`` is a chip number (``/dev/gpiochipN``) or label
    (e.g. ``"pinctrl-rp1"``).
    """

    library: TTLLibrary | Literal["agent"] = FROM_AGENT
    gpiochip: Annotated[int, Field(ge=0)] | str = FROM_AGENT
    out_pin: BcmPin | Literal["agent"] | None = FROM_AGENT
    in_pin: BcmPin | Literal["agent"] | None = FROM_AGENT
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
        uses_picamera2 = (CameraBackend.PICAMERA2, CameraBackend.FAKE)
        if self.backend in uses_picamera2 and self.picamera2 is None:
            self.picamera2 = Picamera2Params()

        # Add other backends here in the future:
        # elif self.backend == CameraBackend.PICAMERA and self.picamera is None:
        #     self.picamera = PiCameraParams()

        return self

    def get_camera_params(self) -> Picamera2Params:
        """Get camera parameters for selected backend."""
        if self.backend in (CameraBackend.PICAMERA2, CameraBackend.FAKE):
            # After validation, this is guaranteed to exist
            assert self.picamera2 is not None
            return self.picamera2
        else:
            raise ValueError(f"Unknown backend: {self.backend}")
