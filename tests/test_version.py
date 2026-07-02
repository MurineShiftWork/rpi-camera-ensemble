"""Test that the installed package exposes a version."""

import importlib.metadata


def test_version_is_non_empty_string():
    version = importlib.metadata.version("rpi-camera-ensemble")
    assert isinstance(version, str)
    assert version
