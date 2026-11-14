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
# Version of the agent API contract (request and reply shapes) within API_PREFIX.
# The conductor refuses an agent that reports another one in /agent/info.
API_SCHEMA_VERSION = 1

FORMAT_DATETIME_FOR_FILENAME = "%Y%m%d%H%M%S"

__all__ = [
    "API_PREFIX",
    "API_SCHEMA_VERSION",
    "CURRENT_API_VERSION",
    "FORMAT_DATETIME_FOR_FILENAME",
    "__version__",
    "load_session",
]
