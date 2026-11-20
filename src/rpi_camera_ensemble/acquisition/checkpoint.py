"""Timing rows written to disk during a recording, off the camera thread.

The frame timestamps and TTL-in edges are held in memory and saved as npz files
when the acquisition stops. A process that is killed or loses power never gets
there, and its video can then not be aligned. So a background thread appends the
rows recorded since its last pass to ``*.ttl_out.partial`` and ``*.ttl_in.partial``
every ``CHECKPOINT_S``: one small append and fsync per file and interval, never a
write from the camera's frame callback, so an SD card that stalls on a write delays
only this thread. After the final npz files are saved the partial files are
removed; one left behind means the acquisition did not stop cleanly, and the
reader recovers the rows from it (``io.models.TTLData.from_partial``).

File format: raw little-endian int64 rows, no header.
  ttl_out.partial: (sensor_ts, monotonic_ts)
  ttl_in.partial:  (kernel_ts, monotonic_ts, level, realtime_ns)
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable
from pathlib import Path

import numpy as np

# Seconds between appends; bounds what a crash loses to this much recording.
CHECKPOINT_S = 60.0

TTL_OUT_COLUMNS = 2
TTL_IN_COLUMNS = 4

RowSource = Callable[[int], "np.ndarray | None"]


class _PartialFile:
    def __init__(self, path: Path, rows: RowSource, columns: int) -> None:
        self.path = path
        self.rows = rows
        self.columns = columns
        self.written = 0

    def append(self) -> None:
        new = self.rows(self.written)
        if new is None or len(new) == 0:
            return
        data = np.ascontiguousarray(new, dtype="<i8").reshape(-1, self.columns)
        with self.path.open("ab") as f:
            f.write(data.tobytes())
            f.flush()
            os.fsync(f.fileno())
        self.written += len(data)


class TimingCheckpoint(threading.Thread):
    """Appends new timing rows to the partial files every ``interval`` seconds."""

    def __init__(
        self,
        files: list[tuple[Path, RowSource, int]],
        interval: float = CHECKPOINT_S,
        logger: logging.Logger | None = None,
    ) -> None:
        super().__init__(name="timing-checkpoint", daemon=True)
        self._files = [_PartialFile(p, rows, cols) for p, rows, cols in files]
        self._interval = interval
        self._stop_event = threading.Event()
        self._logger = logger or logging.getLogger(__name__)
        self.errors = 0

    def run(self) -> None:
        while not self._stop_event.wait(self._interval):
            self.write_once()

    def write_once(self) -> None:
        for f in self._files:
            try:
                f.append()
            except Exception:  # noqa: BLE001 - a failed checkpoint never stops a recording
                self.errors += 1
                self._logger.exception(f"timing checkpoint to {f.path} failed")

    def stop(self) -> None:
        """Stop the thread; the final npz files are written by the normal stop."""
        self._stop_event.set()
        if self.is_alive():
            self.join(timeout=5)

    def discard(self, final_paths: dict[Path, Path]) -> None:
        """Remove each partial file whose final file exists."""
        for f in self._files:
            final = final_paths.get(f.path)
            if final is not None and final.exists():
                f.path.unlink(missing_ok=True)
