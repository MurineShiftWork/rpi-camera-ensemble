"""Hardware facts of one Pi and how they fill in a camera config.

The agent config carries the Pi's GPIO chip, TTL library, TTL pins and sensor mode
(rendered by the deploy). A camera config from the ensemble YAML leaves a field at
``"agent"`` (or ``sensor_mode`` unset) to take the agent's value; any other value
overrides it for that session.

The header GPIO chip is found by its label, because its number depends on the board and
the kernel: ``pinctrl-rp1`` is gpiochip4 on early Pi 5 kernels and gpiochip0 on current
ones; Pi 4 and earlier have ``pinctrl-bcm2711`` / ``pinctrl-bcm2835`` as gpiochip0.
"""

import re
import shutil
import subprocess
from typing import Any

from pydantic import Field

from rpi_camera_ensemble.config._mixin import StrictModel
from rpi_camera_ensemble.config.camera.camera import (
    FROM_AGENT,
    BcmPin,
    CameraConfig,
    TTLLibrary,
)

# Labels of the chip that drives the 40-pin header, in order of preference.
HEADER_GPIOCHIP_LABELS = ("pinctrl-rp1", "pinctrl-bcm2711", "pinctrl-bcm2835")
AUTO = "auto"

# `gpiodetect` (libgpiod 1.x and 2.x): "gpiochip0 [pinctrl-bcm2711] (58 lines)"
_GPIODETECT_LINE = re.compile(r"^gpiochip(\d+)\s+\[([^\]]*)\]", re.MULTILINE)


class AgentHardware(StrictModel):
    """Facts of the agent's Pi, used where a camera config leaves them to the agent.

    ``gpiochip``: ``"auto"`` finds the header chip by label at agent start; a label
    (e.g. ``"pinctrl-rp1"``) selects that chip; a number is ``/dev/gpiochipN``.
    Pins are BCM GPIO numbers (0 to 27 on the header); ``None`` disables that TTL line.
    """

    gpiochip: int | str = AUTO
    ttl_library: TTLLibrary = TTLLibrary.LGPIO
    ttl_out_pin: BcmPin | None = 25
    ttl_in_pin: BcmPin | None = 23
    sensor_mode: dict[str, Any] | None = Field(
        default=None,
        description="picamera2 sensor mode, e.g. {'output_size': [640, 480], "
        "'bit_depth': 10}; unset lets picamera2 choose",
    )


def parse_gpiodetect(output: str) -> dict[int, str]:
    """Chip number to label from ``gpiodetect`` output."""
    return {int(n): label for n, label in _GPIODETECT_LINE.findall(output)}


def detect_gpiochips() -> dict[int, str]:
    """Chip number to label of this machine's GPIO chips, from ``gpiodetect``."""
    exe = shutil.which("gpiodetect")
    if exe is None:
        raise RuntimeError("gpiodetect not found; install the gpiod package")
    result = subprocess.run(
        [exe], capture_output=True, text=True, timeout=10, check=True
    )
    return parse_gpiodetect(result.stdout)


def resolve_gpiochip(spec: int | str, chips: dict[int, str] | None = None) -> int:
    """The chip number for a ``gpiochip`` setting (number, label or ``"auto"``).

    ``chips`` maps chip numbers to labels; it is read with ``gpiodetect`` when not
    given and the setting is not already a number.
    """
    if isinstance(spec, int):
        return spec
    if spec.isdigit():
        return int(spec)
    if chips is None:
        chips = detect_gpiochips()
    by_label = {label: n for n, label in sorted(chips.items(), reverse=True)}
    wanted = HEADER_GPIOCHIP_LABELS if spec == AUTO else (spec,)
    for label in wanted:
        if label in by_label:
            return by_label[label]
    found = ", ".join(f"gpiochip{n} [{label}]" for n, label in sorted(chips.items()))
    raise ValueError(
        f"no GPIO chip labelled {' or '.join(wanted)} (found: {found or 'none'})"
    )


def apply_hardware(
    camera_config: CameraConfig,
    hardware: AgentHardware,
    gpiochip: int | None = None,
) -> CameraConfig:
    """A copy of ``camera_config`` with the fields left to the agent filled in.

    ``gpiochip`` is the agent's resolved chip number; without it the chip is resolved
    from ``hardware.gpiochip`` when the config needs one (lgpio with a TTL pin).
    A label given in the camera config is resolved here as well.
    """
    ttl = camera_config.ttl.model_copy()
    if ttl.library == FROM_AGENT:
        ttl.library = hardware.ttl_library
    if ttl.out_pin == FROM_AGENT:
        ttl.out_pin = hardware.ttl_out_pin
    if ttl.in_pin == FROM_AGENT:
        ttl.in_pin = hardware.ttl_in_pin

    uses_chip = ttl.library == TTLLibrary.LGPIO and (
        ttl.out_pin is not None or ttl.in_pin is not None
    )
    if ttl.gpiochip == FROM_AGENT:
        if gpiochip is not None:
            ttl.gpiochip = gpiochip
        elif uses_chip:
            ttl.gpiochip = resolve_gpiochip(hardware.gpiochip)
    elif isinstance(ttl.gpiochip, str) and uses_chip:
        ttl.gpiochip = resolve_gpiochip(ttl.gpiochip)

    update: dict[str, Any] = {"ttl": ttl}
    params = camera_config.picamera2
    if params is not None and params.sensor_mode is None and hardware.sensor_mode:
        update["picamera2"] = params.model_copy(
            update={"sensor_mode": dict(hardware.sensor_mode)}
        )
    return camera_config.model_copy(update=update)
