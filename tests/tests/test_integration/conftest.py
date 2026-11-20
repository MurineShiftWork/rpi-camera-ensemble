"""Fixtures for end-to-end runs on the fake camera (no Pi, no GPIO)."""

from __future__ import annotations

from pathlib import Path

import pytest

from rpi_camera_ensemble.config.acquisition import (
    AcquisitionSession,
    AcquisitionSettings,
    AgentAcquisitionRequest,
)
from rpi_camera_ensemble.config.camera.camera import (
    CameraBackend,
    CameraConfig,
    TTLParams,
)

FPS = 50


def fake_camera_config(fps: int = FPS) -> CameraConfig:
    """A fake camera at ``fps``, TTL off (no GPIO on the test host)."""
    config = CameraConfig(
        backend=CameraBackend.FAKE,
        min_warmup_before_recording=0,
        preview_stream_enabled=False,
        ttl=TTLParams(out_pin=None, in_pin=None),
    )
    config.get_camera_params().framerate = fps
    return config


@pytest.fixture
def make_request():
    def make(name: str = "run1", **settings) -> AgentAcquisitionRequest:
        return AgentAcquisitionRequest(
            session=AcquisitionSession(
                acquisition_path=Path("sub/run"), acquisition_name=name
            ),
            settings=AcquisitionSettings(**settings),
            camera_config=fake_camera_config(),
        )

    return make
