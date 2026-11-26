"""Detect what the agent's Pi offers, for ``GET /agent/info``.

Only cheap, side-effect-free reads: the camera is never opened here, because the
acquisition process owns it. Sensors are read from the names the kernel gives the
V4L2 sub-devices of the camera pipeline (``imx219 10-0010``), the board from the
device tree. Anything that cannot be read is left empty.
"""

import importlib.util
import re
from pathlib import Path

from rpi_camera_ensemble.config.api_models import AgentCapabilities
from rpi_camera_ensemble.config.selftest import SELFTEST_FEATURE

# Optional API verbs this release serves (``AgentCapabilities.features``)
AGENT_FEATURES = (SELFTEST_FEATURE,)

GPIO_LIBRARIES = ("lgpio", "pigpio")

# Sensor driver names: Sony imx, OmniVision ov, onsemi ar, GalaxyCore gc, Samsung s5k
_SENSOR_RE = re.compile(r"^(imx|ov|ar|gc|s5k)\d+[a-z0-9_]*$")


def _gpio_libraries() -> list[str]:
    return [name for name in GPIO_LIBRARIES if importlib.util.find_spec(name)]


def _camera_models(sysfs: Path) -> list[str]:
    models: set[str] = set()
    for name_file in sorted((sysfs / "class" / "video4linux").glob("*/name")):
        try:
            words = name_file.read_text().split()
        except OSError:
            continue
        if words and _SENSOR_RE.match(words[0].lower()):
            models.add(words[0].lower())
    return sorted(models)


def _board_model(proc: Path) -> str | None:
    try:
        model = (proc / "device-tree" / "model").read_bytes()
    except OSError:
        return None
    return model.rstrip(b"\0").decode(errors="replace").strip() or None


def detect_capabilities(
    sysfs: Path = Path("/sys"), proc: Path = Path("/proc")
) -> AgentCapabilities:
    """GPIO libraries, camera sensors and board model of this machine, and the
    optional verbs of this release."""
    return AgentCapabilities(
        gpio_libraries=_gpio_libraries(),
        camera_models=_camera_models(sysfs),
        board_model=_board_model(proc),
        features=list(AGENT_FEATURES),
    )
