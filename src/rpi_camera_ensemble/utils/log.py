import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from rpi_camera_ensemble.utils import datetime_now_str


def to_json_str(in_dict: dict):
    return json.dumps(in_dict, sort_keys=True, indent=4)


def print_model(model):
    print(to_json_str(in_dict=model.model_dump()))


class LoggingJsonFormatter(logging.Formatter):
    """
    Format logging records as JSON
    -> Can be read like: df = pd.read_json("yourlog.log", lines=True)
    """

    def format(self, record: logging.LogRecord) -> str:
        log_entry = {
            "timestamp": self.formatTime(record, self.datefmt),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "module": record.module,
            "filename": record.filename,
            "line": record.lineno,
        }
        return json.dumps(log_entry)


def setup_logging_to_files(
    log_dir: Path,
    log_file_prefix: str = "agent",
    max_log_files: int = 10,
    log_level: str = "INFO",
) -> logging.Logger:
    """Setup logging with rotating log files"""
    log_dir = Path(log_dir)

    log_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime_now_str()

    # to file
    log_file = log_dir / f"rce--{log_file_prefix}--{timestamp}.log"
    json_formatter = LoggingJsonFormatter()

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=10 * 1024 * 1024,
        backupCount=max_log_files - 1,
    )
    file_handler.setFormatter(json_formatter)

    # to console
    text_formatter = logging.Formatter(
        "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
    )
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(text_formatter)

    root_logger = logging.getLogger()
    root_logger.setLevel(log_level)
    root_logger.addHandler(file_handler)
    root_logger.addHandler(stream_handler)

    logger = logging.getLogger(log_file_prefix)
    logger.info(f"Logging to {log_file}")

    return logger
