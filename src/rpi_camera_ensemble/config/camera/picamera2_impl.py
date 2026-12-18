from enum import StrEnum
from typing import Any

from pydantic import Field, model_validator

from rpi_camera_ensemble.config._mixin import StrictModel

# Enums


class Picamera2StreamFormat(StrEnum):
    MJPEG = "mjpeg"
    H264 = "h264"


class Picamera2VideoEncoder(StrEnum):
    """Video encoder selection."""

    H264 = "h264"
    H264_TTL = "h264_ttl"


# Picamera2


class Picamera2StreamParams(StrictModel):
    """Network streaming configuration."""

    # 'lores' camera config
    pixel_format: str = "YUV420"  # "YUV420", "RGB888", etc.
    resolution: tuple[int, int] = (640, 480)

    # jpeg encoder
    quality: int = Field(default=70, ge=1, le=100)

    # streaming output
    host: str = "0.0.0.0"
    port: int = Field(default=8001, ge=1024, le=65535)
    endpoint: str = "/stream.mjpg"
    max_framerate: int = Field(default=20, ge=1)


class Picamera2EncoderParams(StrictModel):
    """Video encoder configuration."""

    bitrate: int = Field(
        default=10_000_000, description="Bitrate in bits/sec (e.g., 10Mbps)"
    )
    # quality: int | None = Field(
    #     default=None, ge=0, le=100, description="Quality for MJPEG (0-100)"
    # )

    repeat: bool = Field(default=True, description="Repeat encoding for streaming")
    iperiod: int | None = Field(default=30, description="Keyframe interval (frames)")

    def validate_params(self):
        """Validate encoder-specific parameters."""
        if self.encoder == Picamera2VideoEncoder.MJPEG and self.quality is None:
            self.quality = 80
        if (
            self.encoder in [Picamera2VideoEncoder.H264, Picamera2VideoEncoder.H264_TTL]
            and self.bitrate is None
        ):
            self.bitrate = 10_000_000


def _unset(value: Any) -> bool:
    return value is None


class Picamera2Controls(StrictModel):
    """Picamera2 runtime controls."""

    # Get values for obscure params from GUI elements in:
    #  - https://github.com/raspberrypi/picamera2/blob/63f3be10e317c4b4b0a93e357d7db18fe098e9d4/apps/app_full.py

    # FrameDuration and FrameDurationLimits are set in code from the frame rate.

    AeEnable: bool = True
    AwbEnable: bool = True
    AeExposureMode: int = 1  # 0=Normal, 1=Short, 2=Long
    # > libcamera.controls.draft.NoiseReductionModeEnum: 0=off, 1=fast
    NoiseReductionMode: int | None = 1
    Saturation: float | None = 0  # 0=greyscale

    # Manual image controls; unset leaves them to AE and the tuning file. A dim scene
    # should fill the 8-bit range here, before encoding: stretching it afterwards
    # brings out the compression blocks. Unset ones stay out of the request, so a
    # config that sets none of them still works with agents that predate them.
    ExposureTime: int | None = Field(
        default=None,
        gt=0,
        description="Exposure in us, at most 1e6 / framerate",
        exclude_if=_unset,
    )
    AnalogueGain: float | None = Field(default=None, ge=1.0, exclude_if=_unset)
    Contrast: float | None = Field(default=None, ge=0.0, le=32.0, exclude_if=_unset)
    Brightness: float | None = Field(default=None, ge=-1.0, le=1.0, exclude_if=_unset)


class Picamera2VideoConfig(StrictModel):
    """Picamera2 video configuration."""

    # use_case: str = "video"  # "video", "still", etc.
    # -> transform requires conversion into libcamera.Transform object
    transform: dict[str, bool] = Field(
        default_factory=lambda: {"vflip": False, "hflip": False}
    )
    # colour_space: str | None = None  # "Sycc", "Rec709", "Smpte170m"
    # -> default for yuv420 is Smpte170m
    buffer_count: int | None = Field(default=24, ge=1, le=24)
    display: str | None = None  # No preview window by default
    encode: str | None = (
        "main"  # "main", "lores", None -> set in code based on streaming
    )
    # sensor_mode: dict[str, Any] | None = Field(
    #     default=None,
    #     description="Sensor mode selection: {'output_size': (w, h), 'bit_depth': int}"
    # )
    # STREAM CONFIG THAT HAS TO BE DONE IN CODE:
    # main = ({"size": resolution, "format": "YUV420"},)
    # lores = ({"size": STREAM_RESOLUTION, "format": "YUV420"},)


class Picamera2Params(StrictModel):
    """Picamera2-specific parameters."""

    # Main stream params that need to be matched to settings in code
    resolution: tuple[int, int] = (
        960,
        720,
    )  # (1332, 990)  # (1280, 960)  # (1920, 1080)
    # No fixed cap: the reachable rate depends on the sensor mode (imx219 640x480 does
    # ~200 fps); it is checked against the configured mode when the camera starts.
    framerate: int = Field(default=100, ge=1)
    # Optional explicit sensor mode, e.g. {"output_size": [640, 480], "bit_depth": 10};
    # unset lets picamera2 choose the mode from the main resolution.
    sensor_mode: dict[str, Any] | None = None
    pixel_format: str = "YUV420"  # "YUV420", "RGB888", etc.

    video_config: Picamera2VideoConfig = Field(default_factory=Picamera2VideoConfig)
    preview_stream: Picamera2StreamParams = Field(default_factory=Picamera2StreamParams)
    controls: Picamera2Controls = Field(default_factory=Picamera2Controls)

    encoder_type: Picamera2VideoEncoder = Field(default=Picamera2VideoEncoder.H264_TTL)
    encoder_params: Picamera2EncoderParams = Field(
        default_factory=Picamera2EncoderParams
    )

    @model_validator(mode="after")
    def _exposure_fits_frame(self) -> "Picamera2Params":
        exposure = self.controls.ExposureTime
        frame_us = int(1e6 / self.framerate)
        if exposure is not None and exposure > frame_us:
            raise ValueError(
                f"controls.ExposureTime {exposure} us is longer than one frame at "
                f"{self.framerate} fps ({frame_us} us)"
            )
        return self
