import inspect
import math
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from pprint import pformat
from typing import Any

try:
    from libcamera import Transform
    from picamera2 import Picamera2
    from picamera2.encoders import H264Encoder, JpegEncoder
    from picamera2.outputs import FileOutput

    from rpi_camera_ensemble.acquisition.camera.picamera2_encoder import (
        TimestampH264Encoder,
    )
except ImportError as _err:
    raise ImportError(
        "picamera2 is required for PiCamera2Impl. "
        "Please install it via 'pip install picamera2'."
    ) from _err

from rpi_camera_ensemble.acquisition.camera.base import BaseCamera
from rpi_camera_ensemble.acquisition.camera.picamera2_encoder import EncoderFactory
from rpi_camera_ensemble.acquisition.camera.picamera2_streaming import (
    StreamingHandler,
    StreamingOutput,
    StreamingServer,
)
from rpi_camera_ensemble.config._mixin import ConfigMixin
from rpi_camera_ensemble.config.camera.camera import CameraStatus
from rpi_camera_ensemble.config.camera.picamera2_impl import (
    Picamera2Params,
    Picamera2VideoEncoder,
)

# Frame metadata recorded when recording starts: the image settings the camera was
# actually using (camera_controls only holds each control's range and default).
RECORDED_FRAME_METADATA = (
    "ExposureTime",
    "AnalogueGain",
    "DigitalGain",
    "ColourGains",
    "ColourTemperature",
    "Lux",
)
# Controls pinned for the recording when AE and AWB are switched off.
HELD_CONTROLS = ("ExposureTime", "AnalogueGain", "ColourGains")


def _plain(value: Any) -> Any:
    """A YAML-safe copy of a metadata value (tuples and numpy scalars)."""
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    if hasattr(value, "item"):
        return value.item()
    return value


def recorded_frame_metadata(frame_metadata: dict[str, Any]) -> dict[str, Any]:
    """The image settings of one frame, for the acquisition metadata."""
    return {
        name: _plain(frame_metadata[name])
        for name in RECORDED_FRAME_METADATA
        if name in frame_metadata
    }


def freeze_controls(
    frame_metadata: dict[str, Any], configured: dict[str, Any]
) -> dict[str, Any]:
    """Controls that hold the image fixed for a recording.

    AE and AWB are switched off and exposure, gain and colour gains are pinned to
    the last frame's values, so the recording does not drift. A value set in the
    config wins over the frame's.
    """
    held: dict[str, Any] = {"AeEnable": False, "AwbEnable": False}
    for name in HELD_CONTROLS:
        if configured.get(name) is not None:
            held[name] = configured[name]
        elif name in frame_metadata:
            held[name] = _plain(frame_metadata[name])
    if isinstance(held.get("ColourGains"), list):
        held["ColourGains"] = tuple(held["ColourGains"])
    return held


def _accepts(cls: type, name: str) -> bool:
    """Whether ``cls(...)`` takes the keyword ``name``."""
    params = inspect.signature(cls.__init__).parameters
    return name in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    )


def preview_frame_skip(camera_framerate: float, max_framerate: float) -> int:
    """Encode every n-th lores frame, so the preview stays at or below
    ``max_framerate``.

    The preview JPEG encoder runs in the acquisition process next to the main H.264
    encoder (software on a Pi 5); dropping frames before the encoder, not at send
    time, keeps its cost proportional to the preview rate, not the camera rate.
    """
    return max(1, math.ceil(camera_framerate / max_framerate))


def encoder_kwargs(camera_settings, encoder_cls: type | None = None) -> dict[str, Any]:
    """H264 encoder arguments: the frame rate, the encoder params, and the frame rate
    written into the stream header where the encoder supports it.

    Without ``enable_sps_framerate`` the Pi 4 hardware encoder (V4L2) assumes 30 fps
    and spends ``bitrate / 30`` per frame, so at 100 fps the bitrate never limits the
    stream; its size then follows image noise (up to 3.3x the configured bitrate). A
    Pi 5 has no hardware H.264 encoder: picamera2's ``H264Encoder`` is then
    ``LibavH264Encoder``, which takes the frame rate directly and has no
    ``enable_sps_framerate``.
    """
    kwargs: dict[str, Any] = {
        "framerate": camera_settings.framerate,
        **camera_settings.encoder_params.model_dump(),
    }
    if _accepts(encoder_cls or H264Encoder, "enable_sps_framerate"):
        kwargs["enable_sps_framerate"] = True
    return kwargs


class Picamera2Impl(BaseCamera):
    """PiCamera2 backend implementation."""

    camera_start_time: datetime | None = None

    camera: Picamera2 | None = None
    encoder: H264Encoder | None = None
    output: FileOutput | None = None

    # Streaming components
    streaming_output: StreamingOutput | None = None
    streaming_server: StreamingServer | None = None
    streaming_server_thread: threading.Thread | None = None
    streaming_encoder: JpegEncoder | None = None

    def __init__(
        self,
        config: Picamera2Params,
        pre_encoder_callback: Callable[[float], None] | None = None,
        **kwargs,
    ):
        """"""
        # NOTE: could add camera.pre_callback overwrite here for debugging
        # pre_encoder_callback only in Impl class as is specific to backend encoder implementation  # noqa: E501
        self.pre_encoder_callback: Callable[[float], None] | None = pre_encoder_callback
        super().__init__(config=config, **kwargs)

    def _initialize_hardware(self):
        """Initialize PiCamera2 hardware and apply settings."""
        # Grab camera resource
        self.camera = Picamera2()

        camera_settings = self.config.picamera2
        resolution = camera_settings.resolution
        framerate = camera_settings.framerate
        pixel_format = camera_settings.pixel_format
        # Resolve config args into camera config
        # - FrameDurationLimits
        frame_duration_limits = int(1e6 / framerate)

        # - libcamera.Transform <- self.config.picamera2.video_config.transform
        transform_settings = camera_settings.video_config.transform
        if transform_settings.get("hflip") and transform_settings.get("vflip"):
            transform = Transform(hflip=1, vflip=1)
        elif transform_settings.get("hflip"):
            transform = Transform(hflip=1, vflip=0)
        elif transform_settings.get("vflip"):
            transform = Transform(hflip=0, vflip=1)
        else:
            transform = None

        # Assemble video config
        video_config_controls = camera_settings.controls.model_dump(exclude_none=True)
        video_config_controls["FrameDurationLimits"] = (
            frame_duration_limits,
            frame_duration_limits,
        )
        video_config_args = {
            "buffer_count": camera_settings.video_config.buffer_count,
            "controls": video_config_controls,
            "main": {"size": resolution, "format": pixel_format},
            # "raw": {"format": "SRGGB8"},
            # FIXME: make configurable as raw_pixel_format="SRGGB8"
        }
        if transform is not None:
            video_config_args["transform"] = transform
        if camera_settings.sensor_mode:
            video_config_args["sensor"] = dict(camera_settings.sensor_mode)
        if self.config.preview_stream_enabled:
            video_config_args["lores"] = {
                "size": camera_settings.preview_stream.resolution,
                "format": camera_settings.preview_stream.pixel_format,
            }

        video_config = self.camera.create_video_configuration(**video_config_args)

        # Configure camera
        self.camera.configure(camera_config=video_config)
        check_framerate(self.camera, framerate, resolution)
        # self.camera.set_controls(camera_settings.controls.model_dump())
        self.logger.info(f"Setting controls: {pformat(video_config_controls)}")

        self.camera_start_time = datetime.now()
        self.camera.start()

    def _start_preview_impl(self) -> bool:
        """Start preview with MJPEG streaming server."""
        if not self.camera:
            return False

        # With the stream off the camera still runs (warm-up, auto exposure); only
        # the MJPEG server and its encoder are left out.
        if (
            not hasattr(self.config.picamera2, "preview_stream")
            or not self.config.preview_stream_enabled
        ):
            return True

        # if is already previewing, do nothing
        if self.status == CameraStatus.PREVIEWING:
            return True

        # Setup streaming components
        preview_stream_config = self.config.picamera2.preview_stream
        self.streaming_output = StreamingOutput()
        self.streaming_server = StreamingServer(
            (preview_stream_config.host, preview_stream_config.port),
            StreamingHandler,
            streaming_output=self.streaming_output,
            stream_config={
                "endpoint": preview_stream_config.endpoint,
                "max_framerate": preview_stream_config.max_framerate,
            },
        )

        # Start server thread
        self.streaming_server_thread = threading.Thread(
            target=self.streaming_server.serve_forever
        )
        self.streaming_server_thread.daemon = True

        self.streaming_server_thread.start()

        # Start JPEG encoder on lores output
        self.streaming_encoder = JpegEncoder(q=preview_stream_config.quality)
        skip = preview_frame_skip(
            self.config.picamera2.framerate, preview_stream_config.max_framerate
        )
        if hasattr(self.streaming_encoder, "frame_skip_count"):
            self.streaming_encoder.frame_skip_count = skip
        else:
            self.logger.warning(
                "picamera2 has no encoder frame skip: the preview encodes every "
                "frame and is only capped at send time"
            )
        self.camera.start_recording(
            encoder=self.streaming_encoder,
            output=FileOutput(self.streaming_output),
            name="lores",
        )

        return True

    def _start_recording_impl(
        self,
        video_path: str | Path,
        ttl_out_path: str | Path | None = None,
    ) -> bool:
        """Start H.264 recording to file."""
        if not self.camera or not self.camera_start_time is not None:
            return False

        # Wait at least min warmup > (now - timedelta camera start time)
        time_since_camera_start = (
            datetime.now() - self.camera_start_time
        ).total_seconds()
        if (
            self.config.min_warmup_before_recording is not None
            and self.config.min_warmup_before_recording > time_since_camera_start
        ):
            wait_time = (
                self.config.min_warmup_before_recording - time_since_camera_start
            )
            self.logger.info(f"Waiting for camera warmup for {wait_time} seconds")
            time.sleep(wait_time)

        # Record the settings the camera reached, then hold them for the recording
        try:
            frame_metadata = self.camera.capture_metadata()
        except Exception as e:  # noqa: BLE001
            self.logger.warning(f"Could not read frame metadata: {e}")
            frame_metadata = {}
        self.frozen_controls = {"frame": recorded_frame_metadata(frame_metadata)}
        if self.config.freeze_camera_controls_before_recording:
            held = freeze_controls(
                frame_metadata, self.config.picamera2.controls.model_dump()
            )
            self.camera.set_controls(held)
            self.frozen_controls["applied"] = _plain(held)
            self.logger.info("Froze camera controls:\n%s", pformat(held))

        # main output encoder
        camera_settings = self.config.picamera2
        use_ttl_encoder = (
            camera_settings.encoder_type == Picamera2VideoEncoder.H264_TTL
            and self.pre_encoder_callback is not None
            and ttl_out_path is not None
        )

        if use_ttl_encoder:
            self.logger.info(f"Using TTL encoder with timestamp path: {ttl_out_path}")
            self.encoder = EncoderFactory.create(
                encoder=camera_settings.encoder_type,
                pre_encode_callback=self.pre_encoder_callback,
                timestamp_save_path=ttl_out_path,
                instance_name=self.instance_name,
                **encoder_kwargs(camera_settings),
            )

        elif camera_settings.encoder_type == Picamera2VideoEncoder.H264:
            # Warn about incomplete TTL configuration
            if self.pre_encoder_callback is not None and ttl_out_path is None:
                self.logger.warning(
                    "TTL callback present but no timestamp path"
                    " - using standard encoder"
                )
            elif ttl_out_path is not None:
                self.logger.warning(
                    "Timestamp path provided but no callback"
                    f" - ignoring: {ttl_out_path}"
                )

            self.encoder = H264Encoder(**encoder_kwargs(camera_settings))

        else:
            supported = [e.value for e in Picamera2VideoEncoder]
            raise NotImplementedError(
                f"Encoder '{camera_settings.encoder_type}' not supported. "
                f"Available: {supported}"
            )

        # Make output for video
        self.output = FileOutput(file=str(video_path))

        # Start recording on main output
        self.camera.start_recording(
            encoder=self.encoder, output=self.output, name="main"
        )

        return True

    def _stop_impl(self) -> bool:
        """Stop recording and cleanup encoder."""
        if not self.camera:
            return True

        try:
            self.camera.stop_recording()
        finally:
            # Save frame timestamps even if stopping fails (e.g. the camera thread
            # died): they are the only frame times the video has.
            if isinstance(self.encoder, TimestampH264Encoder):
                self.encoder.save_timestamps()

        # Stop preview streaming server
        if self.streaming_server:
            self.streaming_server.shutdown()
        if self.streaming_server_thread:
            self.streaming_server_thread.join(timeout=1)

        self.streaming_output = None
        self.streaming_server = None
        self.streaming_server_thread = None

        return True

    def frame_stats(self) -> dict[str, Any]:
        """Frame count, last frame time and sticky gap statistics (TTL encoder)."""
        enc = self.encoder
        if not isinstance(enc, TimestampH264Encoder):
            return {}
        return {
            "frames": enc.frame_count + enc.frames_not_stored,
            "last_ns": enc.last_monotonic_ns,
            "max_gap_ms": round(enc.max_gap_ns / 1e6, 1),
            "gaps": enc.gaps,
            "frames_missed": enc.frames_missed,
        }

    def capture_frames(
        self, count: int, timeout_s: float
    ) -> list[tuple[int | None, int | None]]:
        """Frames of the main stream from the running camera (started at init).

        Each request is released at once, so the burst holds no buffer; no encoder
        runs, so nothing is written and the TTL callback is not called.
        """
        if not self.camera:
            return []
        deadline = time.monotonic() + timeout_s
        samples: list[tuple[int | None, int | None]] = []
        while len(samples) < count:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                request = self.camera.capture_request(wait=remaining)
            except TimeoutError:
                break
            try:
                sensor_ts = request.get_metadata().get("SensorTimestamp")
                frame_bytes = len(request.make_buffer("main"))
            finally:
                request.release()
            samples.append((sensor_ts, frame_bytes))
        return samples

    def timestamp_rows(self, start: int) -> Any:
        enc = self.encoder
        if not isinstance(enc, TimestampH264Encoder):
            return None
        return enc.rows_since(start)

    def _cleanup_impl(self):
        """Cleanup PiCamera2 resources."""
        # Stop preview/recording
        self._stop_impl()

        # Stop camera & close it
        if self.camera:
            self.camera.stop()
            self.camera.close()

            # TODO: debug what is safe to drop here
            time.sleep(0.1)
            # self.camera = None
            # self.encoder.stop()
            if self.output is not None:
                self.output.close()

            time.sleep(0.1)  # allow libcamera to cleanup
            self.camera = None
            self.encoder = None  # del triggers saving ttl out timestamps
            self.output = None

    def _get_metadata_impl(self, as_dict: bool = False) -> dict:
        """Get current camera control settings for metadata."""
        if self.camera:
            try:
                obj = self.camera.camera_controls.copy()
                ser = ConfigMixin._serialize_types(obj=obj)
                return ser.model_dump() if as_dict else ser
            except (AttributeError, RuntimeError, KeyError):
                return {}
        return {}


def check_framerate(camera: Any, framerate: float, resolution: tuple[int, int]) -> None:
    """Refuse a frame rate the configured sensor mode cannot reach.

    ``FrameDurationLimits`` in ``camera.camera_controls`` holds (min, max, default)
    frame durations in µs for the sensor mode picamera2 chose at ``configure()``. If the
    requested rate is faster than that mode allows, the camera would silently run
    slower; raise instead and name the modes that can reach it (``sensor_mode``).
    """
    limits = camera.camera_controls.get("FrameDurationLimits")
    if not limits:
        return
    max_fps = 1e6 / limits[0]
    if framerate <= max_fps:
        return
    usable = [
        f"{m['size'][0]}x{m['size'][1]} {m.get('bit_depth', '?')}-bit "
        f"(max {m['fps']:.1f} fps)"
        for m in camera.sensor_modes
        if m.get("fps", 0) >= framerate
    ]
    raise ValueError(
        f"{framerate} fps at {resolution[0]}x{resolution[1]}: the chosen sensor mode "
        f"allows at most {max_fps:.1f} fps. Modes that reach it: "
        f"{', '.join(usable) or 'none'}; select one with picamera2.sensor_mode"
    )
