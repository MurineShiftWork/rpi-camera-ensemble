import logging
import stat
import threading
from pathlib import Path

# The agent's log files and their rotated backups: `x.log`, `x.log.1`, `x.log.2`, ...
LOG_FILE_PATTERNS = ("*.log", "*.log.[0-9]*")

# Log lines returned by `GET /agent/logs` without and at most with a `limit`.
DEFAULT_LOG_LINES = 200
MAX_LOG_LINES = 5000


def log_files(log_dir: Path) -> list[Path]:
    """Log files in ``log_dir`` with their rotated backups, oldest first (mtime).

    A file renamed or removed by a rotation between the glob and its ``stat()`` is
    left out instead of failing the listing.
    """
    log_dir = Path(log_dir)
    files = {f for pattern in LOG_FILE_PATTERNS for f in log_dir.glob(pattern)}
    mtimes: dict[Path, float] = {}
    for f in files:
        try:
            st = f.stat()
        except FileNotFoundError:
            continue
        if stat.S_ISREG(st.st_mode):
            mtimes[f] = st.st_mtime
    return sorted(mtimes, key=mtimes.__getitem__)


def _size_or_zero(f: Path) -> int:
    """Size of ``f``, 0 when a rotation removed it since it was listed."""
    try:
        return f.stat().st_size
    except FileNotFoundError:
        return 0


def open_log_files() -> set[Path]:
    """Files the root logger's file handlers currently write to."""
    return {
        Path(h.baseFilename).resolve()
        for h in logging.getLogger().handlers
        if isinstance(h, logging.FileHandler)
    }


class MaintenanceLogCheck(threading.Thread):
    """
    Periodically enforces a maximum log directory size by deleting
    oldest files until the size is below the configured threshold.

    Rotated backups (``*.log.N``) count and are purged like the log files; the file
    the agent currently logs to is never deleted.
    """

    name = "MaintenanceLogCheck"

    def __init__(
        self,
        log_dir: Path,
        max_dir_size_bytes: int,
        check_interval: float,
        shutdown_event: threading.Event,
        logger,
    ):
        super().__init__(daemon=True)
        self.log_dir = Path(log_dir)
        self.max_dir_size = max_dir_size_bytes
        self.check_interval = check_interval
        self.shutdown_event = shutdown_event
        self.logger = logger

    def _purge_oldest(self):
        files = log_files(self.log_dir)
        total = sum(_size_or_zero(f) for f in files)

        if total <= self.max_dir_size:
            return

        self.logger.warning(
            f"Log directory exceeds limit "
            f"({total / 1e6:.1f} MB > {self.max_dir_size / 1e6:.1f} MB). "
            f"Purging oldest logs..."
        )

        in_use = open_log_files()
        for f in files:
            if f.resolve() in in_use:
                continue
            try:
                size = f.stat().st_size
                f.unlink()
                total -= size
                self.logger.info(f"Deleted log file: {f.name} ({size / 1e6:.1f} MB)")
                if total <= self.max_dir_size:
                    break
            except Exception as e:
                self.logger.error(f"Failed to delete {f}: {e}")

    # ------------------------
    def run(self):
        self.logger.info(
            f"LogMaintenanceThread started "
            f"(max={self.max_dir_size / 1e6:.1f} MB, interval={self.check_interval}s)"
        )

        while not self.shutdown_event.is_set():
            self._purge_oldest()
            self.shutdown_event.wait(self.check_interval)

        self.logger.info("LogMaintenanceThread exiting")
