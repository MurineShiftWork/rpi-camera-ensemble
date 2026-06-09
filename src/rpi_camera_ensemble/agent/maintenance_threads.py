import threading
from pathlib import Path


class MaintenanceLogCheck(threading.Thread):
    """
    Periodically enforces a maximum log directory size by deleting
    oldest files until the size is below the configured threshold.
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

    def _get_dir_size(self) -> int:
        return sum(f.stat().st_size for f in self.log_dir.glob("**/*") if f.is_file())

    def _purge_oldest(self):
        files = sorted(
            (f for f in self.log_dir.glob("*.log") if f.is_file()),
            key=lambda f: f.stat().st_mtime,
        )
        total = sum(f.stat().st_size for f in files)

        if total <= self.max_dir_size:
            return

        self.logger.warning(
            f"Log directory exceeds limit "
            f"({total / 1e6:.1f} MB > {self.max_dir_size / 1e6:.1f} MB). "
            f"Purging oldest logs..."
        )

        for f in files:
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
