__author__ = "Lars B. Rollik"

from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from rpi_camera_ensemble.readers import load_session

try:
    __version__ = version(Path(__file__).parent.name)
except PackageNotFoundError:
    __version__ = "0.0.0.dev0"


CURRENT_API_VERSION = "v1"
API_PREFIX = f"/api/{CURRENT_API_VERSION}"

FORMAT_DATETIME_FOR_FILENAME = "%Y%m%d%H%M%S"

__all__ = [
    "API_PREFIX",
    "CURRENT_API_VERSION",
    "FORMAT_DATETIME_FOR_FILENAME",
    "__version__",
    "load_session",
]
