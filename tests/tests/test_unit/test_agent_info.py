"""Agent identity and capabilities for GET /agent/info."""

from rpi_camera_ensemble import API_SCHEMA_VERSION, __version__
from rpi_camera_ensemble.agent import capabilities as caps
from rpi_camera_ensemble.agent.capabilities import detect_capabilities


def _sysfs(tmp_path, names: dict[str, str]):
    sysfs = tmp_path / "sys"
    for dev, name in names.items():
        d = sysfs / "class" / "video4linux" / dev
        d.mkdir(parents=True)
        (d / "name").write_text(name + "\n")
    return sysfs


def test_detects_sensors_and_board(tmp_path, monkeypatch):
    monkeypatch.setattr(caps, "_gpio_libraries", lambda: ["lgpio"])
    sysfs = _sysfs(
        tmp_path,
        {
            "v4l-subdev0": "imx219 10-0010",
            "v4l-subdev1": "csi2",
            "v4l-subdev2": "IMX708 11-001a",
            "video0": "rp1-cfe-csi2_ch0",
            "v4l-subdev3": "imx219 11-0010",
        },
    )
    proc = tmp_path / "proc"
    (proc / "device-tree").mkdir(parents=True)
    (proc / "device-tree" / "model").write_bytes(b"Raspberry Pi 5 Model B Rev 1.0\0")

    found = detect_capabilities(sysfs=sysfs, proc=proc)
    assert found.gpio_libraries == ["lgpio"]
    assert found.camera_models == ["imx219", "imx708"]
    assert found.board_model == "Raspberry Pi 5 Model B Rev 1.0"


def test_nothing_known_is_empty(tmp_path):
    found = detect_capabilities(sysfs=tmp_path / "none", proc=tmp_path / "none")
    assert found.camera_models == []
    assert found.board_model is None
    assert set(found.gpio_libraries) <= set(caps.GPIO_LIBRARIES)


def test_agent_info(tmp_path, monkeypatch):
    import pytest

    pytest.importorskip("fastapi")
    from rpi_camera_ensemble.agent.agent import Agent
    from rpi_camera_ensemble.config.agent import AgentConfig

    agent = Agent(
        AgentConfig(instance_name="cam-a", data_dir=tmp_path, log_dir=tmp_path / "l")
    )
    info = agent.info
    assert info.instance_name == "cam-a"
    assert info.rce_version == __version__
    assert info.api_schema_version == API_SCHEMA_VERSION
