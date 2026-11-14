import subprocess
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

import rpi_camera_ensemble.config.hardware as hardware_module
from rpi_camera_ensemble.config.agent import AgentConfig
from rpi_camera_ensemble.config.camera.camera import CameraConfig, TTLLibrary
from rpi_camera_ensemble.config.hardware import (
    AgentHardware,
    apply_hardware,
    parse_gpiodetect,
    resolve_gpiochip,
)

# `gpiodetect` output as printed on each board.
GPIODETECT_PI4 = """\
gpiochip0 [pinctrl-bcm2711] (58 lines)
gpiochip1 [raspberrypi-exp-gpio] (8 lines)
"""
GPIODETECT_PI3 = """\
gpiochip0 [pinctrl-bcm2835] (54 lines)
gpiochip1 [raspberrypi-exp-gpio] (8 lines)
"""
# Pi 5, early kernels: RP1 after the four SoC chips
GPIODETECT_PI5_EARLY = """\
gpiochip0 [gpio-brcmstb@107d508500] (32 lines)
gpiochip1 [gpio-brcmstb@107d508520] (4 lines)
gpiochip2 [gpio-brcmstb@107d517c00] (17 lines)
gpiochip3 [gpio-brcmstb@107d517c20] (6 lines)
gpiochip4 [pinctrl-rp1] (54 lines)
"""
# Pi 5, current kernels: RP1 is gpiochip0, the SoC chips moved to 10+
GPIODETECT_PI5 = """\
gpiochip0 [pinctrl-rp1] (54 lines)
gpiochip10 [gpio-brcmstb@107d508500] (32 lines)
gpiochip11 [gpio-brcmstb@107d508520] (4 lines)
gpiochip12 [gpio-brcmstb@107d517c00] (17 lines)
gpiochip13 [gpio-brcmstb@107d517c20] (6 lines)
"""


def test_parse_gpiodetect():
    assert parse_gpiodetect(GPIODETECT_PI5) == {
        0: "pinctrl-rp1",
        10: "gpio-brcmstb@107d508500",
        11: "gpio-brcmstb@107d508520",
        12: "gpio-brcmstb@107d517c00",
        13: "gpio-brcmstb@107d517c20",
    }
    assert parse_gpiodetect("") == {}


@pytest.mark.parametrize(
    ("output", "chip"),
    [
        (GPIODETECT_PI4, 0),
        (GPIODETECT_PI3, 0),
        (GPIODETECT_PI5_EARLY, 4),
        (GPIODETECT_PI5, 0),
    ],
)
def test_auto_finds_the_header_chip(output, chip):
    assert resolve_gpiochip("auto", parse_gpiodetect(output)) == chip


def test_resolve_by_label_number_and_digits():
    chips = parse_gpiodetect(GPIODETECT_PI5_EARLY)
    assert resolve_gpiochip("pinctrl-rp1", chips) == 4
    assert resolve_gpiochip("gpio-brcmstb@107d508520", chips) == 1
    assert resolve_gpiochip(3) == 3
    assert resolve_gpiochip("2") == 2


def test_resolve_names_the_chips_found_when_missing():
    with pytest.raises(ValueError, match=r"pinctrl-rp1.*gpiochip0 \[pinctrl-bcm2711\]"):
        resolve_gpiochip("pinctrl-rp1", parse_gpiodetect(GPIODETECT_PI4))


def test_detect_reads_gpiodetect(monkeypatch):
    monkeypatch.setattr(hardware_module.shutil, "which", lambda name: "/usr/bin/x")
    monkeypatch.setattr(
        hardware_module.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(stdout=GPIODETECT_PI5_EARLY),
    )
    assert resolve_gpiochip("auto") == 4


def test_detect_without_gpiodetect(monkeypatch):
    monkeypatch.setattr(hardware_module.shutil, "which", lambda name: None)
    with pytest.raises(RuntimeError, match="gpiodetect"):
        resolve_gpiochip("auto")


# ---------------------------------------------------------------------------
# Camera config fields left to the agent
# ---------------------------------------------------------------------------

HARDWARE = AgentHardware(
    gpiochip="auto",
    ttl_library=TTLLibrary.PIGPIO,
    ttl_out_pin=17,
    ttl_in_pin=None,
    sensor_mode={"output_size": [640, 480], "bit_depth": 10},
)


def test_agent_values_fill_unset_fields():
    cfg = apply_hardware(CameraConfig(), HARDWARE, gpiochip=4)
    assert cfg.ttl.library == TTLLibrary.PIGPIO
    assert (cfg.ttl.gpiochip, cfg.ttl.out_pin, cfg.ttl.in_pin) == (4, 17, None)
    assert cfg.get_camera_params().sensor_mode == {
        "output_size": [640, 480],
        "bit_depth": 10,
    }


def test_ensemble_values_override_the_agent():
    cfg = CameraConfig(
        ttl={"library": "lgpio", "gpiochip": 2, "out_pin": 5, "in_pin": 6},
        picamera2={"sensor_mode": {"output_size": [1332, 990]}},
    )
    out = apply_hardware(cfg, HARDWARE, gpiochip=4)
    assert out.ttl.library == TTLLibrary.LGPIO
    assert (out.ttl.gpiochip, out.ttl.out_pin, out.ttl.in_pin) == (2, 5, 6)
    assert out.get_camera_params().sensor_mode == {"output_size": [1332, 990]}
    # the input config is left as it was
    assert cfg.ttl.gpiochip == 2 and CameraConfig().ttl.out_pin == "agent"


def test_null_pin_disables_it_whatever_the_agent_has():
    cfg = CameraConfig(ttl={"out_pin": None, "in_pin": None})
    out = apply_hardware(cfg, AgentHardware(), gpiochip=0)
    assert (out.ttl.out_pin, out.ttl.in_pin) == (None, None)


def test_gpiochip_label_in_the_camera_config_is_resolved(monkeypatch):
    monkeypatch.setattr(
        hardware_module, "detect_gpiochips", lambda: parse_gpiodetect(GPIODETECT_PI5)
    )
    cfg = CameraConfig(ttl={"gpiochip": "pinctrl-rp1"})
    assert apply_hardware(cfg, AgentHardware(), gpiochip=7).ttl.gpiochip == 0


def test_unresolved_agent_chip_is_resolved_when_needed(monkeypatch):
    monkeypatch.setattr(
        hardware_module, "detect_gpiochips", lambda: parse_gpiodetect(GPIODETECT_PI4)
    )
    assert apply_hardware(CameraConfig(), AgentHardware()).ttl.gpiochip == 0
    # pigpio does not use the chip, so a Pi without it is not an error
    pigpio = AgentHardware(ttl_library=TTLLibrary.PIGPIO, gpiochip="pinctrl-rp1")
    assert apply_hardware(CameraConfig(), pigpio).ttl.gpiochip == "agent"


@pytest.mark.parametrize("pin", [-1, 28, 40])
def test_pins_are_bcm_numbers(pin):
    with pytest.raises(ValidationError):
        CameraConfig(ttl={"out_pin": pin})
    with pytest.raises(ValidationError):
        AgentHardware(ttl_in_pin=pin)


def test_hardware_rejects_unknown_keys():
    with pytest.raises(ValidationError):
        AgentHardware(gpio_chip=4)


@pytest.mark.parametrize("pin", [0, 27])
def test_bcm_pin_bounds_are_inclusive(pin):
    assert CameraConfig(ttl={"in_pin": pin}).ttl.in_pin == pin


def test_agent_config_yaml_with_hardware(tmp_path):
    path = tmp_path / "rce-agent.yaml"
    path.write_text(
        "instance_name: rpi-01\n"
        "hardware:\n"
        "  gpiochip: auto\n"
        "  ttl_library: lgpio\n"
        "  ttl_out_pin: 25\n"
        "  ttl_in_pin: null\n"
        "  sensor_mode: null\n"
    )
    cfg = AgentConfig.from_yaml(path)
    assert cfg.hardware.gpiochip == "auto"
    assert cfg.hardware.ttl_in_pin is None
    assert AgentConfig(instance_name="x").hardware == AgentHardware()


# ---------------------------------------------------------------------------
# Agent
# ---------------------------------------------------------------------------


def test_agent_logs_an_unresolved_chip_and_fails_init_with_503(monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from rpi_camera_ensemble.agent.agent import Agent
    from rpi_camera_ensemble.agent.agent_api_interface import AgentAPIInterface
    from rpi_camera_ensemble.agent.api.factory import create_api

    def no_chip(spec, chips=None):
        raise subprocess.CalledProcessError(1, ["gpiodetect"])

    monkeypatch.setattr(hardware_module, "resolve_gpiochip", no_chip)
    import rpi_camera_ensemble.agent.agent as agent_module

    monkeypatch.setattr(agent_module, "resolve_gpiochip", no_chip)
    warnings: list[str] = []
    fake = SimpleNamespace(
        config=SimpleNamespace(hardware=AgentHardware()),
        _logger=SimpleNamespace(warning=warnings.append, info=lambda msg: None),
    )
    assert Agent._resolve_gpiochip(fake) is None  # type: ignore[arg-type]
    assert "not resolved" in warnings[0]

    fake.gpiochip = None
    agent = SimpleNamespace(
        acquisition_process_mgr=SimpleNamespace(is_live_acquisition=lambda u: False),
        acquisition_dir=lambda acquisition_path: None,
        with_hardware=lambda request: Agent.with_hardware(fake, request),  # type: ignore[arg-type]
    )
    app = create_api()
    app.state.agent_interface = AgentAPIInterface(agent)  # type: ignore[arg-type]
    r = TestClient(app).post(
        "/api/v1/agent/acquisition/init",
        json={
            "session": {"acquisition_path": "rce_test", "acquisition_name": "sess"},
            "settings": {},
            "camera_config": {},
        },
    )
    assert r.status_code == 503
    assert r.json()["success"] is False


def test_init_checks_the_path_before_the_gpio_chip():
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from rpi_camera_ensemble.agent.agent_api_interface import AgentAPIInterface
    from rpi_camera_ensemble.agent.api.factory import create_api

    def outside(acquisition_path):
        raise ValueError("outside the agent data_dir")

    def no_chip(request):
        raise RuntimeError("no GPIO chip")

    agent = SimpleNamespace(
        acquisition_process_mgr=SimpleNamespace(is_live_acquisition=lambda u: False),
        acquisition_dir=outside,
        with_hardware=no_chip,
    )
    app = create_api()
    app.state.agent_interface = AgentAPIInterface(agent)  # type: ignore[arg-type]
    r = TestClient(app).post(
        "/api/v1/agent/acquisition/init",
        json={
            "session": {"acquisition_path": "rce_test", "acquisition_name": "sess"},
            "settings": {},
            "camera_config": {},
        },
    )
    assert r.status_code == 422
    assert "outside the agent data_dir" in r.json()["error"]
