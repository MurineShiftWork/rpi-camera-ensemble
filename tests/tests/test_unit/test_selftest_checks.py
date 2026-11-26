"""Frame checks of the camera selftest, and the capability that announces it."""

import pytest

from rpi_camera_ensemble.acquisition import selftest as selftest_module
from rpi_camera_ensemble.acquisition.process.models import (
    ACQUISITION_FAILED,
    NO_FRAMES,
)
from rpi_camera_ensemble.acquisition.selftest import (
    check_frames,
    run_selftest,
    selftest_camera_config,
)
from rpi_camera_ensemble.agent.capabilities import detect_capabilities
from rpi_camera_ensemble.config.camera.camera import CameraConfig, TTLParams
from rpi_camera_ensemble.config.selftest import (
    SELFTEST_FEATURE,
    AgentSelftestRequest,
    SelftestResult,
)

MS = 1_000_000


def _burst(n, period_ns=20 * MS, size=100):
    return [(i * period_ns, size) for i in range(n)]


def _check(samples, requested=5, fps=50.0):
    return check_frames(samples, requested, fps, 1.0, SelftestResult())


def test_a_regular_burst_passes():
    result = _check(_burst(5))
    assert result.ok and result.reason is None
    assert result.fps_measured == pytest.approx(50.0)
    assert result.frames == 5 and result.frame_bytes_min == 100


@pytest.mark.parametrize(
    ("samples", "code", "reason"),
    [
        (_burst(3), NO_FRAMES, "3 of 5 frames"),
        ([(None, 1), *_burst(4)], ACQUISITION_FAILED, "without a sensor timestamp"),
        (list(reversed(_burst(5))), ACQUISITION_FAILED, "do not increase"),
        (_burst(5, size=0), ACQUISITION_FAILED, "empty frame buffer"),
        (_burst(5, period_ns=100 * MS), ACQUISITION_FAILED, "10 fps measured"),
    ],
)
def test_a_bad_burst_fails(samples, code, reason):
    result = _check(samples)
    assert not result.ok
    assert result.error_code == code
    assert reason in result.reason


def test_the_selftest_never_drives_a_ttl_pin():
    config = CameraConfig(ttl=TTLParams(out_pin=25, in_pin=24))
    ttl = selftest_camera_config(config).ttl
    assert ttl.out_pin is None and ttl.in_pin is None
    assert config.ttl.out_pin == 25  # the caller's config is not changed


def test_a_camera_that_does_not_open_fails_the_selftest(monkeypatch):
    def no_camera(**kwargs):
        raise RuntimeError("no cameras available")

    monkeypatch.setattr(selftest_module, "create_camera", no_camera)
    result = run_selftest(AgentSelftestRequest())
    assert not result.ok
    assert result.error_code == ACQUISITION_FAILED
    assert "no cameras available" in result.reason
    assert result.ended is not None


def test_the_agent_lists_the_selftest(tmp_path):
    capabilities = detect_capabilities(sysfs=tmp_path, proc=tmp_path)
    assert SELFTEST_FEATURE in capabilities.features
