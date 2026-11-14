import sys
from pathlib import Path

import pytest

FIXTURE_DIR = Path(__file__).parents[2] / "fixtures" / "rce_session"


def test_python_version():
    assert sys.version_info >= (3, 10)


def test_package_importable():
    import rpi_camera_ensemble

    assert hasattr(rpi_camera_ensemble, "__version__")


# ---------------------------------------------------------------------------
# Config roundtrips
# ---------------------------------------------------------------------------


def test_camera_config_ttl_defaults_to_the_agent_with_lgpio():
    from rpi_camera_ensemble.config.camera.camera import CameraConfig, TTLLibrary
    from rpi_camera_ensemble.config.hardware import AgentHardware

    cfg = CameraConfig()
    assert cfg.ttl.library == "agent"
    assert cfg.ttl.gpiochip == "agent"
    assert AgentHardware().ttl_library == TTLLibrary.LGPIO


def test_conductor_config_defaults():
    from rpi_camera_ensemble.config.conductor import ConductorConfig

    cfg = ConductorConfig()
    assert cfg.heartbeat_interval == 5.0
    assert cfg.enable_heartbeat is True


def test_ensemble_config_roundtrip(tmp_path):
    from rpi_camera_ensemble.config.acquisition import (
        AgentAcquisitionConfig,
        EnsembleAcquisitionConfig,
    )
    from rpi_camera_ensemble.config.camera.camera import CameraConfig

    ensemble = EnsembleAcquisitionConfig(
        agents={
            "cam01": AgentAcquisitionConfig(
                api_url="http://192.168.1.1:8876",
                camera_config=CameraConfig(),
            )
        }
    )
    path = tmp_path / "ensemble.yaml"
    ensemble.to_yaml(path)
    loaded = EnsembleAcquisitionConfig.from_yaml(path)
    assert "cam01" in loaded.agents
    assert loaded.agents["cam01"].api_url == "http://192.168.1.1:8876"


def test_agent_config_roundtrip(tmp_path):
    from rpi_camera_ensemble.config.agent import AgentConfig

    cfg = AgentConfig(instance_name="test-cam", api_port=9000)
    path = tmp_path / "agent.yaml"
    cfg.to_yaml(path)
    loaded = AgentConfig.from_yaml(path)
    assert loaded.instance_name == "test-cam"
    assert loaded.api_port == 9000


# ---------------------------------------------------------------------------
# TTL factory
# ---------------------------------------------------------------------------


def test_ttl_emitter_unknown_library_raises():
    from rpi_camera_ensemble.utils.ttl.emitter import TTLEmitter

    with pytest.raises(ValueError, match="Unknown library"):
        TTLEmitter(pin=1, duration_us=1000, library="nonexistent")


def test_ttl_receiver_unknown_library_raises():
    from rpi_camera_ensemble.utils.ttl.receiver import TTLReceiver

    with pytest.raises(ValueError, match="Unknown library"):
        TTLReceiver(pin=1, library="nonexistent")


def test_ttl_emitter_lgpio_unavailable_raises_import_error():
    from rpi_camera_ensemble.utils.ttl.emitter import TTLEmitter

    with pytest.raises((ImportError, Exception)):
        TTLEmitter(pin=25, duration_us=1000, library="lgpio")


# ---------------------------------------------------------------------------
# CLI parsers
# ---------------------------------------------------------------------------


def test_agent_cli_parser_run():
    from rpi_camera_ensemble.cli.agent.parser import create_cli_parser

    args = create_cli_parser().parse_args(["run", "--config", "agent.yaml"])
    assert args.command == "run"
    assert args.config == "agent.yaml"


def test_conductor_cli_parser_run():
    from rpi_camera_ensemble.cli.conductor.parser import create_cli_parser

    args = create_cli_parser().parse_args(
        [
            "run",
            "--config",
            "ensemble.yaml",
            "--acquisition-path",
            "/data",
            "--acquisition-name",
            "exp",
        ]
    )
    assert args.command == "run"
    assert args.acquisition_path == "/data"
    assert args.duration is None
    assert args.no_preview is False


def test_acquisition_cli_parser_run():
    from rpi_camera_ensemble.cli.acquisition.acquisition import create_cli_parser

    args = create_cli_parser().parse_args(
        [
            "run",
            "--camera-config",
            "cam.yaml",
            "--name",
            "s001",
            "--output-dir",
            "/data",
        ]
    )
    assert args.command == "run"
    assert args.name == "s001"
    assert args.duration is None


@pytest.mark.skipif(not FIXTURE_DIR.exists(), reason="fixtures not present")
def test_session_detects_two_agents():
    from rpi_camera_ensemble.io import RCESession

    session = RCESession.from_directory(FIXTURE_DIR)
    assert len(session.agents) == 2
    assert "cam01" in session.agents
    assert "cam02" in session.agents


@pytest.mark.skipif(not FIXTURE_DIR.exists(), reason="fixtures not present")
def test_session_core_slots_complete():
    from rpi_camera_ensemble.io import RCESession

    session = RCESession.from_directory(FIXTURE_DIR)
    for agent_id, agent in session.agents.items():
        assert agent.ttl_out.is_present, f"{agent_id} missing ttl_out"
        assert agent.ttl_in.is_present, f"{agent_id} missing ttl_in"
        assert agent.video_h264.is_present, f"{agent_id} missing video"


@pytest.mark.skipif(not FIXTURE_DIR.exists(), reason="fixtures not present")
def test_session_ttl_out_loaded():
    from rpi_camera_ensemble.io import RCESession

    session = RCESession.from_directory(FIXTURE_DIR)
    ttl = session.agents["cam01"].ttl_out.loaded
    assert ttl is not None
    assert ttl.sensor_ts is not None
    assert ttl.sensor_ts.shape == (500,)
    assert ttl.monotonic_ts is not None
    assert ttl.sensor_ts.dtype.kind == "i"


@pytest.mark.skipif(not FIXTURE_DIR.exists(), reason="fixtures not present")
def test_session_ttl_in_loaded():
    from rpi_camera_ensemble.io import RCESession

    session = RCESession.from_directory(FIXTURE_DIR)
    ttl = session.agents["cam01"].ttl_in.loaded
    assert ttl is not None
    assert ttl.timestamp is not None
    assert ttl.data is not None
    assert len(ttl) == 500


@pytest.mark.skipif(not FIXTURE_DIR.exists(), reason="fixtures not present")
def test_session_video_present_not_loaded():
    from rpi_camera_ensemble.io import RCESession

    session = RCESession.from_directory(FIXTURE_DIR)
    for agent in session.agents.values():
        assert agent.video_h264.is_present
        assert agent.video_h264.available.exists()
        assert not agent.video_h264.is_loaded


@pytest.mark.skipif(not FIXTURE_DIR.exists(), reason="fixtures not present")
def test_session_conductor_ensemble_loaded():
    from rpi_camera_ensemble.io import RCESession

    session = RCESession.from_directory(FIXTURE_DIR)
    assert session.conductor is not None
    assert session.conductor.ensemble.is_loaded
    assert "agents" in session.conductor.ensemble.loaded


@pytest.mark.skipif(not FIXTURE_DIR.exists(), reason="fixtures not present")
def test_session_load_false_no_data():
    from rpi_camera_ensemble.io import RCESession

    session = RCESession.from_directory(FIXTURE_DIR, load=False)
    agent = session.agents["cam01"]
    assert agent.ttl_out.is_present
    assert not agent.ttl_out.is_loaded


@pytest.mark.skipif(not FIXTURE_DIR.exists(), reason="fixtures not present")
def test_validate_session_runs():
    from rpi_camera_ensemble.io import RCESession, validate_session

    session = RCESession.from_directory(FIXTURE_DIR)
    qc = validate_session(session)
    assert qc.n_agents == 2
    assert "cam01" in qc.agents
    assert qc.agents["cam01"].n_frames == 500
    assert qc.agents["cam01"].effective_fps > 0
    assert qc.agents["cam01"].ttl_in_count == 500
    assert qc.agents["cam01"].has_video
    assert not qc.agents["cam01"].errors
    assert qc.ttl_in_counts_consistent


@pytest.mark.skipif(not FIXTURE_DIR.exists(), reason="fixtures not present")
def test_session_summary_structure():
    from rpi_camera_ensemble.io import RCESession

    session = RCESession.from_directory(FIXTURE_DIR)
    s = session.summary()
    assert "path" in s
    assert "agents" in s
    assert "cam01" in s["agents"]
    assert "slots" in s["agents"]["cam01"]


@pytest.mark.skipif(not FIXTURE_DIR.exists(), reason="fixtures not present")
def test_session_qc_print_report(capsys):
    from rpi_camera_ensemble.io import RCESession, validate_session

    session = RCESession.from_directory(FIXTURE_DIR)
    qc = validate_session(session)
    qc.print_report()
    out = capsys.readouterr().out
    assert "cam01" in out
    assert "frames" in out


@pytest.mark.skipif(not FIXTURE_DIR.exists(), reason="fixtures not present")
def test_session_missing_dir_raises():
    from rpi_camera_ensemble.io import RCESession

    with pytest.raises(NotADirectoryError):
        RCESession.from_directory("/nonexistent/path")


# ---------------------------------------------------------------------------
# readers.load_session public entry point
# ---------------------------------------------------------------------------


def test_load_session_exported_from_top_level():
    import rpi_camera_ensemble
    from rpi_camera_ensemble.readers import load_session

    assert rpi_camera_ensemble.load_session is load_session


@pytest.mark.skipif(not FIXTURE_DIR.exists(), reason="fixtures not present")
def test_load_session_returns_rce_session():
    from rpi_camera_ensemble.io import RCESession
    from rpi_camera_ensemble.readers import load_session

    session = load_session(FIXTURE_DIR)
    assert isinstance(session, RCESession)
    assert len(session.agents) == 2
    assert "cam01" in session.agents
    assert "cam02" in session.agents


@pytest.mark.skipif(not FIXTURE_DIR.exists(), reason="fixtures not present")
def test_load_session_accepts_str_path():
    from rpi_camera_ensemble.readers import load_session

    session = load_session(str(FIXTURE_DIR))
    assert len(session.agents) == 2


@pytest.mark.skipif(not FIXTURE_DIR.exists(), reason="fixtures not present")
def test_load_session_matches_from_directory():
    from rpi_camera_ensemble.io import RCESession
    from rpi_camera_ensemble.readers import load_session

    via_reader = load_session(FIXTURE_DIR)
    via_classmethod = RCESession.from_directory(FIXTURE_DIR)

    assert via_reader.summary() == via_classmethod.summary()
    assert set(via_reader.agents) == set(via_classmethod.agents)

    reader_ttl = via_reader.agents["cam01"].ttl_out.loaded
    direct_ttl = via_classmethod.agents["cam01"].ttl_out.loaded
    assert reader_ttl is not None and direct_ttl is not None
    assert reader_ttl.sensor_ts.shape == direct_ttl.sensor_ts.shape


@pytest.mark.skipif(not FIXTURE_DIR.exists(), reason="fixtures not present")
def test_load_session_load_false_no_data():
    from rpi_camera_ensemble.readers import load_session

    session = load_session(FIXTURE_DIR, load=False)
    agent = session.agents["cam01"]
    assert agent.ttl_out.is_present
    assert not agent.ttl_out.is_loaded


def test_load_session_missing_dir_raises():
    from rpi_camera_ensemble.readers import load_session

    with pytest.raises(NotADirectoryError):
        load_session("/nonexistent/path")


def test_request_wire_dict_keeps_null_ttl_pins(tmp_path):
    from rpi_camera_ensemble.config.acquisition import (
        AgentAcquisitionConfig,
        AgentAcquisitionRequest,
        EnsembleAcquisitionConfig,
    )
    from rpi_camera_ensemble.config.camera.camera import CameraConfig

    camera = CameraConfig()
    camera.ttl.out_pin = None
    camera.ttl.in_pin = None
    ensemble = EnsembleAcquisitionConfig(
        agents={
            "cam01": AgentAcquisitionConfig(api_url="http://x", camera_config=camera)
        }
    )
    ensemble.initialize_session("sub", "acq")
    wire = ensemble.get_agent_request("cam01").to_dict()
    assert wire["camera_config"]["ttl"]["out_pin"] is None
    assert wire["camera_config"]["ttl"]["in_pin"] is None
    revalidated = AgentAcquisitionRequest.model_validate(wire)
    assert revalidated.camera_config.ttl.out_pin is None
    assert revalidated.camera_config.ttl.in_pin is None

    path = tmp_path / "ensemble.yaml"
    ensemble.to_yaml(path)
    assert (
        EnsembleAcquisitionConfig.from_yaml(path)
        .agents["cam01"]
        .camera_config.ttl.out_pin
        is None
    )
