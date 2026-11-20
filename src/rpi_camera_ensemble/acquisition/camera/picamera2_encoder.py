import logging
import sys
import threading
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
from rpi_camera_ensemble.utils.atomic import atomic_savez

# Rows per timestamp chunk: 30 min at 200 fps, 5.8 MB. Chunks are appended as frames
# arrive, so there is no frame limit; growing one array instead would copy every row
# recorded so far inside the camera thread.
#
# The buffer is bounded only by memory. On Linux, with the default memory overcommit,
# an allocation that does not fit is not refused with MemoryError: the pages are
# committed while the chunk is filled and the OOM killer ends a process instead. So
# `frames_not_stored` (frames counted without a row, after a MemoryError) is
# effectively unreachable there; it guards platforms or limits (ulimit -v, strict
# overcommit) that do refuse allocations.
CHUNK_FRAMES = 360_000
# Rows filled per step when preparing a chunk; between steps the GIL is free for the
# camera thread.
_FILL_ROWS = 16_384


class TimestampH264Encoder(H264Encoder):
    """Timestamp-capturing encoder based on H264Encoder"""

    def __init__(
        self,
        *args,
        pre_encode_callback: Callable | None = None,
        timestamp_save_path: str | Path | None = None,
        instance_name: str = "",
        chunk_frames: int = CHUNK_FRAMES,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        # inputs
        self.pre_encode_callback: Callable | None = pre_encode_callback
        self.timestamp_save_path = timestamp_save_path
        self.instance_name = instance_name or "standalone"
        assert isinstance(chunk_frames, int) and chunk_frames > 0
        self.chunk_frames = chunk_frames

        # vars
        self.frame_count = 0  # frames with a stored timestamp row
        self.frames_not_stored = 0  # only when a new chunk could not be allocated
        self.last_monotonic_ns: int | None = None
        self._saved = False
        # Sticky gap statistics from sensor timestamps: a gap is a frame interval
        # longer than 1.5 nominal periods; frames missed estimates the dropped frames.
        framerate = kwargs.get("framerate")
        self.period_ns: float | None = 1e9 / framerate if framerate else None
        self.max_gap_ns = 0
        self.gaps = 0
        self.frames_missed = 0
        self._last_sensor_ts: int | None = None
        self.logger = logging.getLogger(
            f"{self.__class__.__name__}[{self.instance_name}]"
        )
        # Rows (sensor_ts, monotonic_ts); the last chunk is filled up to _pos
        self._chunks: list[np.ndarray] = []
        self._pos = 0
        # The next chunk, prepared by a background thread once the current one is
        # half full, so the camera thread only swaps it in at the boundary
        self._spare: np.ndarray | None = None
        self._spare_lock = threading.Lock()
        self._prefetch: threading.Thread | None = None
        if not self._add_chunk():
            raise MemoryError("no memory for the frame timestamp buffer")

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
        """Store the frame's sensor and monotonic timestamps; never drops silently."""
        sensor_ts = request.get_metadata().get("SensorTimestamp", -1)
        monotonic_ts = time.monotonic_ns()
        self.last_monotonic_ns = monotonic_ts
        self._track_gap(sensor_ts)

        if self._pos == self.chunk_frames and not self._add_chunk():
            self.frames_not_stored += 1
            return
        self._chunks[-1][self._pos] = (sensor_ts, monotonic_ts)
        self._pos += 1
        self.frame_count += 1
        if self._pos == max(1, self.chunk_frames // 2):
            self._start_prefetch()

    def _new_chunk(self) -> np.ndarray:
        """An empty chunk (rows of -1), filled in steps; raises MemoryError."""
        chunk = np.empty((self.chunk_frames, 2), dtype=np.int64)
        for start in range(0, self.chunk_frames, _FILL_ROWS):
            chunk[start : start + _FILL_ROWS] = -1
        return chunk

    def _start_prefetch(self) -> None:
        """Prepare the next chunk in a background thread, unless one is pending."""
        if self._spare is not None or (
            self._prefetch is not None and self._prefetch.is_alive()
        ):
            return
        self._prefetch = threading.Thread(
            target=self._prefetch_chunk, name="timestamp-chunk", daemon=True
        )
        self._prefetch.start()

    def _prefetch_chunk(self) -> None:
        try:
            chunk = self._new_chunk()
        except MemoryError:
            return  # the camera thread retries at the boundary and logs the failure
        with self._spare_lock:
            self._spare = chunk

    def _add_chunk(self) -> bool:
        """Append the prepared chunk, or a new one if none is ready yet.

        Returns False (logged once) when there is no memory.
        """
        with self._spare_lock:
            chunk, self._spare = self._spare, None
        try:
            if chunk is None:
                chunk = self._new_chunk()
        except MemoryError:
            if not self.frames_not_stored:
                self.logger.error(
                    f"No memory for more frame timestamps after {self.frame_count} "
                    "frames; later frames are counted but have no timestamp row"
                )
            return False
        self._chunks.append(chunk)
        self._pos = 0
        return True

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

    def rows_since(self, start: int) -> np.ndarray:
        """Stored rows from ``start`` on, readable from another thread.

        Lock-free: the camera thread writes a row before it counts it in
        ``frame_count`` and only appends chunks, so every row below a snapshot of
        ``frame_count`` is complete and its chunk exists.
        """
        stop = self.frame_count
        if start >= stop:
            return np.empty((0, 2), dtype=np.int64)
        size = self.chunk_frames
        parts = []
        i = start
        while i < stop:
            chunk, offset = divmod(i, size)
            take = min(size - offset, stop - i)
            parts.append(self._chunks[chunk][offset : offset + take])
            i += take
        return np.concatenate(parts)

    def get_timestamps(self) -> np.ndarray:
        """Return the captured timestamps, one row per stored frame."""
        if self.frames_not_stored:
            self.logger.error(
                f"{self.frames_not_stored} frames have no timestamp row (out of memory)"
            )
        parts = [*self._chunks[:-1], self._chunks[-1][: self._pos]]
        return np.concatenate(parts)

    def save_timestamps(self, path: str | None = None):
        """Save timestamps to an npz file, once.

        Note:
            The stop path and camera cleanup both call this; only the first call
            writes, so a later call (possibly cut short by a kill) cannot replace a
            complete file. The write is atomic (temporary file, fsync, rename).
        """
        if self._saved:
            self.logger.debug("Frame timestamps already saved, skipping")
            return
        save_path = path or self.timestamp_save_path
        if save_path:
            ts = self.get_timestamps()
            written = atomic_savez(
                save_path,
                sensor_ts=ts[:, 0],
                monotonic_ts=ts[:, 1],
            )
            self._saved = True
            self.logger.info(
                f"Saved frame timestamps to '{written}' [frames = {ts.shape[0]}]"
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
