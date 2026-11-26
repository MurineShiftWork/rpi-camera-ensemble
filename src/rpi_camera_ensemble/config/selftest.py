"""Request and result of the agent's camera selftest (``POST
/agent/acquisition/selftest``).

The selftest opens the camera, waits for a few frames and closes it. It writes no
file, emits no TTL pulse and has no session: its outcome is kept as
``last_selftest``, apart from ``last_session``.
"""

from datetime import datetime

from pydantic import BaseModel, Field

from rpi_camera_ensemble.config._mixin import StrictModel
from rpi_camera_ensemble.config.camera.camera import CameraConfig

# Listed in ``AgentCapabilities.features`` by agents that serve the selftest;
# clients call it only when it is there.
SELFTEST_FEATURE = "acquisition_selftest"

SELFTEST_FRAMES_DEFAULT = 10
SELFTEST_FRAMES_MAX = 200
SELFTEST_TIMEOUT_S_DEFAULT = 3.0
SELFTEST_TIMEOUT_S_MAX = 10.0
# A burst slower than this share of the configured frame rate fails.
SELFTEST_MIN_FPS_RATIO = 0.5


class AgentSelftestRequest(StrictModel):
    """What the selftest checks; every field has a default, so the body is optional.

    ``camera_config`` is the agent's camera config of the ensemble (backend, sensor
    mode, resolution, frame rate); without it the defaults are used. Its TTL
    settings are ignored: the selftest never drives a TTL pin.
    """

    camera_config: CameraConfig | None = None
    frames: int = Field(default=SELFTEST_FRAMES_DEFAULT, ge=2, le=SELFTEST_FRAMES_MAX)
    # Seconds to wait for ``frames`` once the camera is open
    timeout_s: float = Field(
        default=SELFTEST_TIMEOUT_S_DEFAULT, gt=0, le=SELFTEST_TIMEOUT_S_MAX
    )


class SelftestResult(BaseModel):
    """Outcome of one selftest; ``ok`` False whenever any check or step failed."""

    ok: bool = False
    started: datetime | None = None
    ended: datetime | None = None
    frames_requested: int = 0
    frames: int = 0
    fps_expected: float | None = None
    fps_measured: float | None = None
    # Smallest frame buffer of the burst, in bytes (None if the backend has none)
    frame_bytes_min: int | None = None
    # Why it failed, None when ok
    reason: str | None = None
    error_code: str | None = None


class AgentSelftestResponse(BaseModel):
    """Reply of ``POST /agent/acquisition/selftest``; ``selftest`` is None only when
    the selftest was refused (another acquisition holds the camera)."""

    success: bool
    error: str | None = None
    # Set on failure: wrong_state (refused), no_frames or acquisition_failed
    error_code: str | None = None
    selftest: SelftestResult | None = None
