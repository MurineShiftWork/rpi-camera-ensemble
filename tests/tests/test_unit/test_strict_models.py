"""Strict input models, tolerant responses, ensemble schema_version."""

import logging
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from rpi_camera_ensemble.config.acquisition import (
    ENSEMBLE_SCHEMA_VERSION,
    AcquisitionConfigsResponse,
    AcquisitionStatusResponse,
    AgentAcquisitionRequest,
    EnsembleAcquisitionConfig,
)
from rpi_camera_ensemble.config.agent import AgentConfig

REPO = Path(__file__).parents[3]


def _ensemble(**top) -> dict:
    return {
        "agents": {
            "cam01": {"api_url": "http://cam-a.local:8876", "camera_config": {}}
        },
        **top,
    }


@pytest.mark.parametrize(
    "path",
    [
        ("typo_top",),
        ("settings", "max_recording_duration"),
        ("agents", "cam01", "url"),
        ("agents", "cam01", "camera_config", "ttl", "out_pn"),
        ("agents", "cam01", "camera_config", "picamera2", "fps"),
        ("agents", "cam01", "camera_config", "picamera2", "controls", "Brightnes"),
    ],
)
def test_ensemble_rejects_unknown_keys(path):
    data = _ensemble(settings={})
    node = data
    for key in path[:-1]:
        node = node.setdefault(key, {})
    node[path[-1]] = 1
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        EnsembleAcquisitionConfig.model_validate(data)


def test_agent_config_rejects_unknown_keys(tmp_path):
    path = tmp_path / "agent.yaml"
    path.write_text(yaml.safe_dump({"instance_name": "cam-a", "api_prot": 9000}))
    with pytest.raises(ValidationError, match="api_prot"):
        AgentConfig.from_yaml(path)


@pytest.mark.parametrize("model", [EnsembleAcquisitionConfig, AgentConfig])
def test_errors_do_not_echo_a_misspelt_token(tmp_path, model):
    data = _ensemble() if model is EnsembleAcquisitionConfig else {}
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({**data, "api_tokn": "example-secret-value"}))
    with pytest.raises(ValidationError, match="api_tokn") as exc:
        model.from_yaml(path)
    assert "example-secret-value" not in str(exc.value)


def test_request_rejects_unknown_keys():
    with pytest.raises(ValidationError):
        AgentAcquisitionRequest.model_validate(
            {
                "session": {"acquisition_path": "a", "acquisition_name": "b", "x": 1},
                "settings": {},
                "camera_config": {},
            }
        )


def test_responses_tolerate_unknown_keys():
    status = AcquisitionStatusResponse.model_validate({"running": True, "new": 1})
    assert status.running is True
    AcquisitionConfigsResponse.model_validate({"running": False, "new": 1})


def test_schema_version_missing_is_current_without_warning(caplog):
    with caplog.at_level(logging.DEBUG):
        config = EnsembleAcquisitionConfig.model_validate(_ensemble())
    assert config.schema_version == ENSEMBLE_SCHEMA_VERSION == 1
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert config.to_dict()["schema_version"] == 1


def test_schema_version_newer_is_refused():
    with pytest.raises(ValidationError, match="newer than this rpi-camera-ensemble"):
        EnsembleAcquisitionConfig.model_validate(
            _ensemble(schema_version=ENSEMBLE_SCHEMA_VERSION + 1)
        )


def test_schema_version_roundtrip(tmp_path):
    config = EnsembleAcquisitionConfig.model_validate(_ensemble(schema_version=1))
    config.to_yaml(tmp_path / "e.yaml")
    assert EnsembleAcquisitionConfig.from_yaml(tmp_path / "e.yaml") == config


@pytest.mark.parametrize(
    "name",
    ["ensemble.yaml", "ensemble.session.yaml", "cameras.yaml"],
)
def test_sample_ensemble_configs_are_valid(name):
    EnsembleAcquisitionConfig.from_yaml(REPO / "examples" / "configs" / name)


def test_sample_agent_config_is_valid():
    AgentConfig.from_yaml(REPO / "examples" / "configs" / "agent.yaml")


def test_conductor_template_is_valid():
    from rpi_camera_ensemble.cli.conductor.entrypoint import _ENSEMBLE_TEMPLATE

    config = EnsembleAcquisitionConfig.model_validate(
        yaml.safe_load(_ENSEMBLE_TEMPLATE)
    )
    assert config.schema_version == 1
