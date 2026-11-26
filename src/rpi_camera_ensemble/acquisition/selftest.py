"""The camera selftest: open the camera, check a short burst of frames, close it.

Runs inside the acquisition process (``AcquisitionProcess`` with a selftest
request), so the camera is opened and released by the same process code as a
session. The camera is created without the pre-encoder callback and nothing is
recorded: no file is written and no TTL pulse is emitted. Every failure, an
exception included, becomes a result with ``ok`` False.
"""

import logging
from datetime import datetime

from rpi_camera_ensemble.acquisition.camera.base import BaseCamera
from rpi_camera_ensemble.acquisition.camera.factory import create_camera
from rpi_camera_ensemble.acquisition.process.models import (
    ACQUISITION_FAILED,
    NO_FRAMES,
)
from rpi_camera_ensemble.config.camera.camera import CameraConfig, TTLParams
from rpi_camera_ensemble.config.selftest import (
    SELFTEST_MIN_FPS_RATIO,
    AgentSelftestRequest,
    SelftestResult,
)

log = logging.getLogger(__name__)


def selftest_camera_config(config: CameraConfig | None) -> CameraConfig:
    """The camera config the selftest opens: ``config`` (or the defaults), TTL off."""
    config = config if config is not None else CameraConfig()
    return config.model_copy(update={"ttl": TTLParams(out_pin=None, in_pin=None)})


def check_frames(
    samples: list[tuple[int | None, int | None]],
    requested: int,
    fps_expected: float | None,
    timeout_s: float,
    result: SelftestResult,
) -> SelftestResult:
    """Fill ``result`` from the captured ``(sensor_ts_ns, frame_bytes)`` samples.

    Fails when fewer than ``requested`` frames arrived, a frame has no sensor
    timestamp, the timestamps do not increase, a frame buffer is empty, or the
    burst ran slower than ``SELFTEST_MIN_FPS_RATIO`` of ``fps_expected``.
    """
    result.frames = len(samples)
    sizes = [size for _, size in samples if size is not None]
    result.frame_bytes_min = min(sizes) if sizes else None
    stamps = [ts for ts, _ in samples]

    def failed(reason: str, code: str = ACQUISITION_FAILED) -> SelftestResult:
        result.ok, result.reason, result.error_code = False, reason, code
        return result

    if len(samples) < requested:
        return failed(
            f"{len(samples)} of {requested} frames within {timeout_s:g} s", NO_FRAMES
        )
    if any(ts is None for ts in stamps):
        return failed("frames without a sensor timestamp")
    known = [ts for ts in stamps if ts is not None]
    if any(b <= a for a, b in zip(known, known[1:], strict=False)):
        return failed("sensor timestamps do not increase")
    if result.frame_bytes_min is not None and result.frame_bytes_min <= 0:
        return failed("empty frame buffer")
    span_s = (known[-1] - known[0]) / 1e9
    result.fps_measured = round((len(known) - 1) / span_s, 2)
    if fps_expected and result.fps_measured < SELFTEST_MIN_FPS_RATIO * fps_expected:
        return failed(
            f"{result.fps_measured:g} fps measured, {fps_expected:g} fps configured"
        )
    result.ok, result.reason, result.error_code = True, None, None
    return result


def run_selftest(
    request: AgentSelftestRequest, instance_name: str | None = None
) -> SelftestResult:
    """Open the camera, capture ``request.frames`` within ``request.timeout_s``,
    close it, and return the checked result; never raises."""
    result = SelftestResult(started=datetime.now(), frames_requested=request.frames)
    camera: BaseCamera | None = None
    try:
        config = selftest_camera_config(request.camera_config)
        result.fps_expected = float(config.get_camera_params().framerate)
        camera = create_camera(config=config, instance_name=instance_name)
        samples = camera.capture_frames(request.frames, request.timeout_s)
        check_frames(
            samples, request.frames, result.fps_expected, request.timeout_s, result
        )
    except Exception as e:  # noqa: BLE001 - any failure is a failed selftest
        log.exception("Camera selftest failed")
        result.ok = False
        result.reason = f"{type(e).__name__}: {e}"
        result.error_code = ACQUISITION_FAILED
    finally:
        if camera is not None:
            camera.cleanup()
            if camera.is_error and result.ok:
                result.ok = False
                result.reason = f"camera release failed: {camera.last_error}"
                result.error_code = ACQUISITION_FAILED
        result.ended = datetime.now()
    return result
