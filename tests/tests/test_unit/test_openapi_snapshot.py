"""The agent API schema matches the committed openapi.json."""

import json
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from rpi_camera_ensemble.agent.api.openapi import agent_openapi, dumps  # noqa: E402

SNAPSHOT = Path(__file__).parents[3] / "openapi.json"
REGENERATE = "python -m rpi_camera_ensemble.agent.api.openapi openapi.json"


def test_openapi_matches_the_snapshot():
    live = agent_openapi()
    committed = json.loads(SNAPSHOT.read_text())
    assert live == committed, (
        f"the agent API schema differs from {SNAPSHOT.name}; if the change is "
        f"intended, regenerate it from the repository root with `{REGENERATE}` "
        "and commit it. If a request model changed (a field added, removed, "
        "renamed or retyped), also bump API_SCHEMA_VERSION in "
        "rpi_camera_ensemble/__init__.py"
    )


def test_snapshot_file_is_in_the_generated_form():
    assert SNAPSHOT.read_text() == dumps(json.loads(SNAPSHOT.read_text()))


def test_snapshot_leaves_out_the_package_version():
    assert "version" not in agent_openapi()["info"]
