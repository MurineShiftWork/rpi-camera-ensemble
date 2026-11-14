"""An acquisition path and name must stay inside the data directory."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from rpi_camera_ensemble.config.acquisition import (
    AgentAcquisitionRequest,
    EnsembleAcquisitionConfig,
    check_acquisition_location,
)

FIXTURE_DIR = Path(__file__).parents[2] / "fixtures" / "rce_session"


@pytest.mark.parametrize(
    "path, name",
    [("a", "x"), ("a/b/c", "x.y"), (".", "x"), ("a/./b", "x__y")],
)
def test_accepts_relative_locations(path, name):
    check_acquisition_location(path, name)


@pytest.mark.parametrize(
    "path, name, words",
    [
        ("/data", "x", "relative"),
        ("~/data", "x", "relative"),
        ("a/../b", "x", "'..'"),
        ("..", "x", "'..'"),
        ("C:\\x", "x", "relative"),
        ("C:/x", "x", "relative"),
        ("C:x", "x", "relative"),
        ("\\x", "x", "relative"),
        ("\\\\host\\share\\x", "x", "relative"),
        ("..\\..\\x", "x", "'..'"),
        ("a\\b", "x", "'/' as separator"),
        ("a", "b/c", "separator"),
        ("a", "b\\c", "separator"),
        ("a", "..", "separator"),
        ("a", "", "separator"),
    ],
)
def test_refuses_locations_outside(path, name, words):
    with pytest.raises(ValueError, match=words):
        check_acquisition_location(path, name)
    with pytest.raises(ValidationError, match=words):
        AgentAcquisitionRequest.model_validate(
            {
                "session": {"acquisition_path": path, "acquisition_name": name},
                "settings": {},
                "camera_config": {},
            }
        )


def test_new_session_is_checked():
    ensemble = EnsembleAcquisitionConfig.model_validate(
        {"agents": {"cam01": {"api_url": "cam-a.local", "camera_config": {}}}}
    )
    with pytest.raises(ValueError, match="relative"):
        ensemble.initialize_session("/abs", "x")
    assert ensemble.session is None


def test_saved_session_with_absolute_path_still_loads():
    path = next(FIXTURE_DIR.glob("*.ensemble.yaml"))
    ensemble = EnsembleAcquisitionConfig.from_yaml(path)
    assert ensemble.session is not None
    assert ensemble.session.acquisition_path.is_absolute()
