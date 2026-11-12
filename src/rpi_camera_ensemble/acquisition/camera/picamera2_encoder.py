import logging
import sys
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np

try:
    from picamera2.encoders import H264Encoder
except ImportError as _err:
    raise ImportError(
        "picamera2 is required for TimestampH264Encoder. "
        "Please install it via 'pip install picamera2'."
    ) from _err

from rpi_camera_ensemble.config.camera.picamera2_impl import Picamera2VideoEncoder


class TimestampH264Encoder(H264Encoder):
    """Timestamp-capturing encoder based on H264Encoder"""

    def __init__(
        self,
        *args,
        pre_encode_callback: Callable | None = None,
        timestamp_save_path: str | Path | None = None,
        instance_name: str = "",
        max_frames: int = 2_000_000,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        # inputs
        self.pre_encode_callback: Callable | None = pre_encode_callback
        self.timestamp_save_path = timestamp_save_path
        self.instance_name = instance_name or "standalone"
        assert isinstance(max_frames, int)
        self.max_frames = max_frames

        # vars
        self.frame_count = 0
        self._saved = False
        # Sticky gap statistics from sensor timestamps: a gap is a frame interval
        # longer than 1.5 nominal periods; frames missed estimates the dropped frames.
        framerate = kwargs.get("framerate")
        self.period_ns: float | None = 1e9 / framerate if framerate else None
        self.max_gap_ns = 0
        self.gaps = 0
        self.frames_missed = 0
        self._last_sensor_ts: int | None = None
        # Pre-allocate for 2 hours at 120Hz + 10% buffer
        self.timestamps = np.zeros((self.max_frames, 2), dtype=np.int64)
        self.timestamps.fill(-1)
        self.logger = logging.getLogger(
            f"{self.__class__.__name__}[{self.instance_name}]"
        )

    # def set_callback(self, callback: Callable):
    #     """Set the pre-encode callback."""
    #     self.pre_encode_callback = callback

    def encode(self, stream, request):
        """
        Override picamera2 base encoder's `encode` method
        with timestamp capture logic.
        """
        # 1) Call callback with encode signature
        if self.pre_encode_callback:
            self.pre_encode_callback(self, stream, request)

        # 2) Store timestamps
        self._store_timestamp(request)

        # 3) Call super class encode
        return super().encode(stream, request)

    def _store_timestamp(self, request):
        """Helper method to store timestamps in numpy array."""
        if self.frame_count < len(self.timestamps):
            sensor_ts = request.get_metadata().get("SensorTimestamp", -1)
            monotonic_ts = time.monotonic_ns()

            self.timestamps[self.frame_count, 0] = sensor_ts
            self.timestamps[self.frame_count, 1] = monotonic_ts
            self.frame_count += 1
            self._track_gap(sensor_ts)

    def _track_gap(self, sensor_ts: int) -> None:
        """Update the sticky max gap, gap count and missed-frame estimate."""
        last, self._last_sensor_ts = self._last_sensor_ts, sensor_ts
        if last is None or sensor_ts < 0 or last < 0:
            return
        gap = sensor_ts - last
        self.max_gap_ns = max(self.max_gap_ns, gap)
        if self.period_ns and gap > 1.5 * self.period_ns:
            self.gaps += 1
            self.frames_missed += round(gap / self.period_ns) - 1

    def get_timestamps(self):
        """Return captured timestamps, trimmed to actual count."""
        return self.timestamps[: self.frame_count, :]

    def save_timestamps(self, path: str | None = None):
        """Save timestamps to numpy file."""
        save_path = path or self.timestamp_save_path
        if save_path:
            ts = self.get_timestamps()
            np.savez(
                save_path,
                sensor_ts=ts[:, 0],
                monotonic_ts=ts[:, 1],
            )
            self._saved = True
            self.logger.info(
                f"Saved frame timestamps to '{str(save_path)}' [frames = {ts.shape[0]}]"
            )

    def __del__(self):
        """Save timestamps if nothing saved them yet (e.g. stop was never reached).

        Skipped during interpreter shutdown: by then numpy's imports fail
        ("sys.meta_path is None"), and the normal stop path has already saved the file.
        """
        if self.timestamp_save_path and not self._saved and not sys.is_finalizing():
            self.save_timestamps()


class EncoderFactory:
    """Factory for creating timestamp-capturing encoders."""

    @staticmethod
    def create(
        encoder: Picamera2VideoEncoder = Picamera2VideoEncoder.H264_TTL,
        pre_encode_callback: Callable | None = None,
        timestamp_save_path: str | Path | None = None,
        *args,
        **kwargs,
    ):
        """
        Create TSEncoder subclass of the given encoder.

        Args:
            encoder: Encoder class to subclass (default: Picamera2VideoEncoder.H264)
            pre_encode_callback: Callback called before each encode
            timestamp_save_path: Path to save timestamps on exit
            *args, **kwargs: Arguments for encoder constructor
        """
        if encoder == Picamera2VideoEncoder.H264_TTL:
            ts_encoder = TimestampH264Encoder(
                *args,
                pre_encode_callback=pre_encode_callback,
                timestamp_save_path=timestamp_save_path,
                **kwargs,
            )

            return ts_encoder
        else:
            raise NotImplementedError(
                "Only TimestampH264Encoder is currently supported."
            )
