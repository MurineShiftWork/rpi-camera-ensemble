import logging
import shutil
from datetime import datetime
from pathlib import Path

from rpi_camera_ensemble import FORMAT_DATETIME_FOR_FILENAME
from rpi_camera_ensemble.config.api_models import DiskUsageResponse


def _bytes_to_gb(b):
    return round(b / (1024**3), 2)


def get_data_dir_disk_usage(data_dir: Path) -> DiskUsageResponse:
    disk_usage = shutil.disk_usage(data_dir)
    return DiskUsageResponse(
        total_gb=_bytes_to_gb(disk_usage.total),
        used_gb=_bytes_to_gb(disk_usage.used),
        free_gb=_bytes_to_gb(disk_usage.free),
    )


def setup_process_logger(
    log_level: str = "INFO", logger_name: str = ""
) -> logging.Logger:
    """Setup CLI logger."""
    logging.basicConfig(
        level=getattr(logging, log_level, logging.INFO),
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    logger = logging.getLogger(logger_name)
    logger.debug(f"Starting logger '{logger_name}'")
    return logger


def resolve_path(path: str | Path) -> Path:
    return Path(path).expanduser().resolve(strict=False)


def datetime_now_str(dt_format: str | None = None) -> str:
    if dt_format is None:
        dt_format = FORMAT_DATETIME_FOR_FILENAME
    return datetime.now().strftime(dt_format)
