"""An acquisition path and name must stay inside the data directory."""

from pathlib import Path, PureWindowsPath

import pytest
from pydantic import ValidationError

from rpi_camera_ensemble.config.acquisition import (
    AcquisitionSession,
    AgentAcquisitionRequest,
    EnsembleAcquisitionConfig,
    check_acquisition_location,
    posix_acquisition_path,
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


# --- a conductor on Windows ---


@pytest.mark.parametrize(
    "path",
    [
        "s1\\s1__20260101\\s1__20260101__msw__seq",
        PureWindowsPath("s1/s1__20260101/s1__20260101__msw__seq"),
    ],
)
def test_windows_path_becomes_posix(path):
    assert posix_acquisition_path(path) == "s1/s1__20260101/s1__20260101__msw__seq"


def test_session_from_a_windows_path_sends_slashes():
    ensemble = EnsembleAcquisitionConfig.model_validate(
        {"agents": {"cam01": {"api_url": "cam-a.local", "camera_config": {}}}}
    )
    ensemble.initialize_session("s1\\s1__20260101\\acq", "acq")
    request = ensemble.get_agent_request("cam01").to_dict()
    assert request["session"]["acquisition_path"] == "s1/s1__20260101/acq"
    AgentAcquisitionRequest.model_validate(request)  # what the agent accepts


def test_windows_session_path_serialises_with_slashes():
    # on a Windows conductor the stored path is a WindowsPath, whose str() has '\\'
    session = AcquisitionSession.model_construct(
        acquisition_path=PureWindowsPath("s1/s1__20260101/acq"), acquisition_name="acq"
    )
    assert session.model_dump(mode="json")["acquisition_path"] == "s1/s1__20260101/acq"
    check_acquisition_location(PureWindowsPath("s1/acq"), "acq")


def test_agent_still_refuses_a_backslash_on_the_wire():
    with pytest.raises(ValueError, match="'/' as separator"):
        check_acquisition_location("a\\b", "x")
