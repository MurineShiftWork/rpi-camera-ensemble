"""A camera without a sensor: frames come from a timer at the configured frame rate.

It goes through the same acquisition, process and agent code as the picamera2
backend, so the agent and conductor can be run end to end without a Pi. Each frame
calls the pre-encoder callback (the TTL-out pulse) while recording, and the frame
timestamps are saved like the picamera2 TTL encoder's (``sensor_ts``,
``monotonic_ts``; here the sensor time is the monotonic time of the tick). The video
file holds one line per recorded frame, not a video.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from rpi_camera_ensemble.acquisition.camera.base import BaseCamera
from rpi_camera_ensemble.utils.atomic import atomic_savez

# Gaps longer than this many frame periods count as missed frames, as on picamera2.
_GAP_PERIODS = 1.5


class FakeCamera(BaseCamera):
    """Timer-driven frames with the ``picamera2`` frame rate of the camera config."""

    def __init__(
        self,
        config,
        pre_encoder_callback: Callable[..., None] | None = None,
        **kwargs,
    ) -> None:
        self.pre_encoder_callback = pre_encoder_callback
        self._thread: threading.Thread | None = None
        self._stop_ticks = threading.Event()
        self._lock = threading.Lock()
        self._recording = False
        self._rows: list[tuple[int, int]] = []
        self._video: Any = None
        self._ttl_out_path: Path | None = None
        self._saved = False
        self._last_ns: int | None = None
        self._max_gap_ns = 0
        self._gaps = 0
        self._missed = 0
        # Frames collected by capture_frames, and the count it waits for
        self._samples: list[tuple[int | None, int | None]] = []
        self._sample_count = 0
        self._sampled = threading.Event()
        super().__init__(config=config, **kwargs)

    # BaseCamera

    def _initialize_hardware(self) -> None:
        params = self.config.get_camera_params()
        self.framerate = float(params.framerate)
        self.period_ns = int(1e9 / self.framerate)
        width, height = params.resolution
        # Bytes of one frame of the main stream, as a 32-bit RGB buffer
        self.frame_bytes = int(width) * int(height) * 4

    def _start_preview_impl(self) -> bool:
        if self._thread is None:
            self._stop_ticks.clear()
            self._thread = threading.Thread(
                target=self._tick, name="fake-camera", daemon=True
            )
            self._thread.start()
        return True

    def _start_recording_impl(
        self, video_path: str | Path, ttl_out_path: str | Path | None = None
    ) -> bool:
        with self._lock:
            # closed in _stop_impl, which every way out of a recording reaches
            self._video = Path(video_path).open("w")  # noqa: SIM115
            self._ttl_out_path = Path(ttl_out_path) if ttl_out_path else None
            self._rows = []
            self._saved = False
            self._recording = True
        return True

    def _stop_impl(self) -> bool:
        self._stop_ticks.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
        with self._lock:
            self._recording = False
            if self._video is not None:
                self._video.close()
                self._video = None
        self._save_timestamps()
        return True

    def _get_metadata_impl(self, as_dict: bool = False) -> dict:
        return {"backend": "fake", "FrameRate": self.framerate}

    def _cleanup_impl(self) -> None:
        self._stop_impl()

    def frame_stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "frames": len(self._rows),
                "last_ns": self._last_ns,
                "max_gap_ms": round(self._max_gap_ns / 1e6, 1),
                "gaps": self._gaps,
                "frames_missed": self._missed,
            }

    def capture_frames(
        self, count: int, timeout_s: float
    ) -> list[tuple[int | None, int | None]]:
        with self._lock:
            self._samples = []
            self._sample_count = count
            self._sampled.clear()
        started_ticks = self._thread is None
        self._start_preview_impl()
        try:
            self._sampled.wait(timeout_s)
        finally:
            with self._lock:
                self._sample_count = 0
                samples = list(self._samples)
            if started_ticks:
                self._stop_ticks.set()
                if self._thread is not None:
                    self._thread.join(timeout=2)
                    self._thread = None
        return samples[:count]

    def timestamp_rows(self, start: int) -> Any:
        with self._lock:
            rows = self._rows[start:]
        return np.array(rows, dtype=np.int64).reshape(-1, 2)

    # frames

    def _tick(self) -> None:
        next_ns = time.monotonic_ns()
        while not self._stop_ticks.is_set():
            next_ns += self.period_ns
            delay = (next_ns - time.monotonic_ns()) / 1e9
            if delay > 0 and self._stop_ticks.wait(delay):
                break
            self._frame(time.monotonic_ns())

    def _frame(self, now_ns: int) -> None:
        with self._lock:
            if self._last_ns is not None:
                gap = now_ns - self._last_ns
                self._max_gap_ns = max(self._max_gap_ns, gap)
                if gap > _GAP_PERIODS * self.period_ns:
                    self._gaps += 1
                    self._missed += round(gap / self.period_ns) - 1
            self._last_ns = now_ns
            if len(self._samples) < self._sample_count:
                self._samples.append((now_ns, self.frame_bytes))
                if len(self._samples) >= self._sample_count:
                    self._sampled.set()
            if not self._recording:
                return
            self._rows.append((now_ns, now_ns))
            self._video.write(f"{len(self._rows) - 1} {now_ns}\n")
        if self.pre_encoder_callback is not None:
            self.pre_encoder_callback()

    def _save_timestamps(self) -> None:
        """Save the frame timestamps once, as the picamera2 TTL encoder does."""
        with self._lock:
            if self._saved or self._ttl_out_path is None:
                return
            ts = np.array(self._rows, dtype=np.int64).reshape(-1, 2)
            self._saved = True
        atomic_savez(self._ttl_out_path, sensor_ts=ts[:, 0], monotonic_ts=ts[:, 1])
        self.logger.info(f"Saved frame timestamps [frames = {ts.shape[0]}]")
