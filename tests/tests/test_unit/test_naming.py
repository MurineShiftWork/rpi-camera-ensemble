"""One file naming scheme for the agent, the conductor and the session reader."""

import logging
import shutil
from datetime import datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from rpi_camera_ensemble import naming
from rpi_camera_ensemble.config.acquisition import AcquisitionPaths
from rpi_camera_ensemble.config.agent import AgentConfig
from rpi_camera_ensemble.readers import load_session

FIXTURE_DIR = Path(__file__).parents[2] / "fixtures" / "rce_session"


def test_build_and_parse_roundtrip():
    name = naming.file_name("sub.a__b", "cam01", "20260101120000", naming.TTL_OUT)
    assert name == "sub.a__b.rce.cam01.20260101120000.ttl_out.npz"
    parsed = naming.parse_file_name(name)
    assert parsed == naming.RceFileName(
        "sub.a__b", "cam01", "20260101120000", "ttl_out.npz"
    )
    assert parsed.run == "20260101120000"
    assert not parsed.is_conductor
    assert str(parsed) == name


@pytest.mark.parametrize(
    "name",
    ["video.h264", "x.rce.cam01.2026.video.h264", "x.rce.cam.01.20260101120000.v"],
)
def test_parse_rejects_other_names(name):
    assert naming.parse_file_name(name) is None


def test_existing_fixture_names_parse():
    for path in FIXTURE_DIR.iterdir():
        parsed = naming.parse_file_name(path.name)
        assert parsed is not None
        assert parsed.basename == "t000_test__20260101_120000_000000__fixedsubjects"


@pytest.mark.parametrize("name", ["rpi.1", "conductor", "", "-cam", "cam 1", "a/b"])
def test_bad_agent_names(name):
    with pytest.raises(ValueError):
        naming.check_agent_name(name)
    with pytest.raises(ValidationError):
        AgentConfig(instance_name=name)


def test_agent_paths_use_the_shared_names(tmp_path):
    start = datetime(2026, 1, 2, 3, 4, 5)
    paths = AcquisitionPaths(
        data_root=tmp_path,
        acquisition_path="sub",
        basename="acq",
        instance_name="cam01",
        timestamp=naming.timestamp_str(start),
    )
    for path, filetype in [
        (paths.video, naming.VIDEO),
        (paths.ttl_in, naming.TTL_IN),
        (paths.ttl_out, naming.TTL_OUT),
        (paths.debug_ttl_emitter, naming.DEBUG_TTL_TX),
    ]:
        parsed = naming.parse_file_name(path.name)
        assert parsed == naming.RceFileName("acq", "cam01", "20260102030405", filetype)


def _touch_run(directory: Path, run: str, agents=("cam01", "pi_b")) -> None:
    for agent in agents:
        for filetype in (naming.VIDEO, naming.TTL_IN):
            (directory / naming.file_name("acq", agent, run, filetype)).touch()
    (
        directory / naming.file_name("acq", naming.CONDUCTOR, run, naming.ENSEMBLE)
    ).write_text("agents: {}\n")


def test_reader_accepts_any_agent_name(tmp_path):
    _touch_run(tmp_path, "20260101120000")
    session = load_session(tmp_path, load=False)
    assert set(session.agents) == {"cam01", "pi_b"}
    assert session.run == "20260101120000"
    assert session.conductor is not None


def test_reader_keeps_runs_apart(tmp_path, caplog):
    _touch_run(tmp_path, "20260101120000")
    _touch_run(tmp_path, "20260101130000", agents=("cam01",))

    with caplog.at_level(logging.WARNING):
        latest = load_session(tmp_path, load=False)
    assert "2 runs" in caplog.text
    assert latest.runs == ["20260101120000", "20260101130000"]
    assert latest.run == "20260101130000"
    assert set(latest.agents) == {"cam01"}
    assert latest.agents["cam01"].video_h264.available.name.endswith(
        "20260101130000.video.h264"
    )

    first = load_session(tmp_path, load=False, run="20260101120000")
    assert set(first.agents) == {"cam01", "pi_b"}
    assert all(
        a.video_h264.available.name.split(".")[3] == "20260101120000"
        for a in first.agents.values()
    )

    with pytest.raises(ValueError, match="runs found"):
        load_session(tmp_path, run="20990101000000")


def test_reader_reads_the_fixture_unchanged(tmp_path):
    shutil.copytree(FIXTURE_DIR, tmp_path / "s")
    session = load_session(tmp_path / "s")
    assert set(session.agents) == {"cam01", "cam02"}
    assert session.runs == ["20260101120000"]


def test_conductor_config_copies_use_the_shared_names(tmp_path):
    pytest.importorskip("aiohttp")
    from rpi_camera_ensemble.conductor.conductor import Conductor
    from rpi_camera_ensemble.config.acquisition import EnsembleAcquisitionConfig
    from rpi_camera_ensemble.config.conductor import ConductorConfig

    ensemble = EnsembleAcquisitionConfig.model_validate(
        {"agents": {"cam01": {"api_url": "cam-a.local:8876", "camera_config": {}}}}
    )
    conductor = Conductor(
        ConductorConfig(log_dir=tmp_path / "log", data_dir=tmp_path / "data"), ensemble
    )
    conductor.start()
    try:
        conductor.initialize_acquisition("sub", "acq")  # no agents set up
    finally:
        conductor.stop()
    session = load_session(tmp_path / "data" / "sub")
    assert session.conductor is not None
    assert session.conductor.ensemble.loaded["agents"]["cam01"]
    assert session.conductor.cfg.is_present
    assert session.run == naming.timestamp_str(ensemble.session.acquisition_start_time)
