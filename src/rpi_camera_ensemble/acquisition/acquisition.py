import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import yaml

from rpi_camera_ensemble.acquisition import checkpoint
from rpi_camera_ensemble.acquisition.camera.factory import create_camera
from rpi_camera_ensemble.acquisition.checkpoint import (
    TTL_IN_COLUMNS,
    TTL_OUT_COLUMNS,
    TimingCheckpoint,
)
from rpi_camera_ensemble.config.acquisition import (
    AcquisitionConfigsResponse,
    AcquisitionDebugInfo,
    AcquisitionPaths,
    AcquisitionSession,
    AcquisitionSettings,
    AcquisitionStatusResponse,
)
from rpi_camera_ensemble.config.camera.camera import CameraConfig, CameraStatus
from rpi_camera_ensemble.config.hardware import AgentHardware, apply_hardware
from rpi_camera_ensemble.utils.ttl.emitter import TTLEmitter, TTLEmitterBase
from rpi_camera_ensemble.utils.ttl.receiver import TTLReceiver, TTLReceiverBase

# Seconds without a new frame while recording before the status reports a stall.
FRAME_STALL_S = 2.0


class UUIDMismatchError(ValueError):
    """A stop named a different (or malformed) acquisition UUID; nothing was stopped."""


class Acquisition:
    """Acquisition manages Camera & TTL objects"""

    ttl_emitter: TTLEmitter | TTLEmitterBase | None = None
    ttl_receiver: TTLReceiver | TTLReceiverBase | None = None
    _recording_started_ns: int | None = None
    _ttl_saved: bool = False
    _checkpoint: TimingCheckpoint | None = None

    # Set by stop(): the recording stopped cleanly but got no frame.
    recorded_no_frames: bool = False

    def __init__(
        self,
        session: AcquisitionSession,
        settings: AcquisitionSettings,
        paths: AcquisitionPaths,
        camera_config: CameraConfig,
        instance_name: str | None = None,
    ) -> None:
        # Fields left to the agent are filled in by the agent before the process
        # starts; a standalone acquisition takes the hardware defaults.
        camera_config = apply_hardware(camera_config, AgentHardware())

        # Inputs
        self.session: AcquisitionSession = session
        self.settings: AcquisitionSettings = settings
        self.paths: AcquisitionPaths = paths
        self.camera_config: CameraConfig = camera_config
        self.instance_name: str = instance_name or "standalone"
        self.logger = logging.getLogger(f"Acquisition[{self.instance_name}]")
        self.frame_callback_errors: int = 0
        self.frame_callback_error: str | None = None

        # General settings (the agent's process manager enforces the limit)
        self.max_recording_duration_sec = self.settings.max_recording_duration_sec

        # Make Camera & TTL objects
        camera_init_args: dict[str, Any] = {
            "config": camera_config,
            "instance_name": self.instance_name,
        }

        if self.camera_config.ttl.out_pin is not None:
            self.ttl_emitter = TTLEmitter(
                library=self.camera_config.ttl.library,  # FIXME: value call necessary?
                pin=self.camera_config.ttl.out_pin,
                duration_us=self.camera_config.ttl.out_duration_us,
                gpiochip=self.camera_config.ttl.gpiochip,
                out_mode=self.camera_config.ttl.out_mode,
            )

            # Runs in the camera thread for every frame: an exception here would stop
            # the camera silently, so it is counted and reported in the status instead.
            def pre_encoder_callback(*args, **kwargs):
                try:
                    self.ttl_emitter.emit()
                except Exception as e:  # noqa: BLE001
                    self.frame_callback_errors += 1
                    self.frame_callback_error = f"{type(e).__name__}: {e}"

            camera_init_args["pre_encoder_callback"] = pre_encoder_callback

        if self.camera_config.ttl.in_pin is not None:
            self.ttl_receiver = TTLReceiver(
                library=self.camera_config.ttl.library,
                pin=self.camera_config.ttl.in_pin,
                gpiochip=self.camera_config.ttl.gpiochip,
            )

        # Create camera
        self.camera = create_camera(**camera_init_args)
        # Write camera metadata & controls after warmup
        self.write_metadata()

        # Success
        self.logger.info("Acquisition initialized")

    def start_preview(self) -> bool:
        """Start camera preview."""
        return self.camera.start_preview()

    def start_recording(self) -> UUID:
        """Start recording session."""
        # start listening to TTL-in
        if self.ttl_receiver is not None and not self.ttl_receiver.is_recording():
            self.ttl_receiver.start_recording()

        self._recording_started_ns = time.monotonic_ns()
        success = self.camera.start_recording(
            video_path=self.paths.video,
            ttl_out_path=self.paths.ttl_out,
        )
        if not success:
            raise RuntimeError("Camera recording failed to start")
        self._start_checkpoint()

        self.logger.info(
            f"Recording started (session: {self.session.acquisition_uuid})"
        )
        return self.session.acquisition_uuid

    def stop(self, acquisition_uuid: UUID | str) -> bool:
        """Stop recording and save data.

        Returns:
            True when the camera stopped cleanly, or was initialized and never
            started (nothing to stop, e.g. init then stop without a preview). A
            recording that got no frame also stops cleanly, and sets
            `recorded_no_frames` for the caller to report; False
            when it is in ERROR or another state it cannot stop from, or its stop
            failed. The TTL files are saved in every case.

        Raises:
            UUIDMismatchError: `acquisition_uuid` is not this session's; nothing is
                stopped or saved, so a stale or mistaken stop cannot end a recording.
        """
        try:
            if isinstance(acquisition_uuid, str):
                acquisition_uuid = UUID(acquisition_uuid)
        except ValueError as e:
            raise UUIDMismatchError(
                f"invalid acquisition uuid '{acquisition_uuid}'"
            ) from e

        # Validate session ID to protect acquisition
        if acquisition_uuid != self.session.acquisition_uuid:
            msg = (
                "acquisition uuid mismatch "
                f"[{acquisition_uuid} != {self.session.acquisition_uuid}]"
            )
            self.logger.error(msg)
            raise UUIDMismatchError(msg)

        if not self.camera.is_previewing and not self.camera.is_recording:
            self._save_ttl_events()
            if self.camera.status == CameraStatus.INITIALIZED:
                self.logger.info("Acquisition stopped before preview or recording")
                return True
            self.logger.warning(
                f"Acquisition stop called but status '{self.camera.status.value}'"
            )
            return False

        # Stop camera; the TTL files are saved whatever the camera stop does
        was_recording = self.camera.is_recording
        self._stop_checkpoint()
        try:
            success = self.camera.stop()
        finally:
            self._save_ttl_events()
            self._discard_checkpoint()
        if not success:
            self.logger.error("Acquisition stop failed at camera stop")
            return False

        # A backend without frame statistics reports no count: never claimed empty.
        frames = self.camera.frame_stats().get("frames")
        self.recorded_no_frames = was_recording and frames == 0
        if self.recorded_no_frames:
            self.logger.error("Recording stopped, but the camera delivered no frame")

        dts = round(
            (
                datetime.now()
                - self.session.acquisition_start_time.replace(tzinfo=None)
            ).total_seconds(),
            3,
        )
        # dts = round((datetime.now() - self.session.acquisition_start_time).total_seconds(), 3)  # noqa: E501
        self.logger.info(f"Acquisition stopped [{dts}s]")
        return True

    def _start_checkpoint(self) -> None:
        """Start appending timing rows to the partial files (see `checkpoint`)."""
        if self._checkpoint is not None:
            return
        files = [
            (self.paths.ttl_out_partial, self.camera.timestamp_rows, TTL_OUT_COLUMNS)
        ]
        if self.ttl_receiver is not None:
            files.append(
                (self.paths.ttl_in_partial, self.ttl_receiver.edge_rows, TTL_IN_COLUMNS)
            )
        self._checkpoint = TimingCheckpoint(
            files, interval=checkpoint.CHECKPOINT_S, logger=self.logger
        )
        self._checkpoint.start()

    def _stop_checkpoint(self) -> None:
        if self._checkpoint is not None:
            self._checkpoint.stop()

    def _discard_checkpoint(self) -> None:
        """Remove the partial files once the final files are saved."""
        if self._checkpoint is not None:
            self._checkpoint.discard(
                {
                    self.paths.ttl_out_partial: self.paths.ttl_out,
                    self.paths.ttl_in_partial: self.paths.ttl_in,
                }
            )

    def _save_ttl_events(self) -> None:
        """Save TTL-in edges and the emitter log once, each independently; never raises.

        Note:
            Called from `stop` and again from `cleanup`, so every way out of the
            acquisition process saves them; `_ttl_saved` makes the second call a no-op
            instead of a FileExistsError.
        """
        if self._ttl_saved:
            return
        self._ttl_saved = True
        if self.ttl_receiver is not None:
            try:
                if self.ttl_receiver.is_recording():
                    self.ttl_receiver.stop_recording()
                self.ttl_receiver.save_events(filepath=self.paths.ttl_in)
            except Exception:  # noqa: BLE001
                self.logger.exception("TTL-in events not saved")
        if self.ttl_emitter is not None:
            try:
                self.ttl_emitter.save_events(filepath=self.paths.debug_ttl_emitter)
            except Exception:  # noqa: BLE001
                self.logger.exception("TTL emitter log not saved")

    def _frame_watchdog(self) -> tuple[AcquisitionDebugInfo, list[str]]:
        """Frame count, time since the last frame, and problems to report."""
        problems = []
        stats = self.camera.frame_stats()
        frames, last_ns = stats.get("frames"), stats.get("last_ns")
        since = None
        if last_ns is not None:
            since = round((time.monotonic_ns() - last_ns) / 1e9, 3)
        if self.camera.is_recording:
            started = self._recording_started_ns
            stalled_for = since
            if frames == 0 and started is not None:
                stalled_for = (time.monotonic_ns() - started) / 1e9
            if stalled_for is not None and stalled_for > FRAME_STALL_S:
                problems.append(f"no new frames for {stalled_for:.1f} s")
        max_gap_ms = stats.get("max_gap_ms")
        if max_gap_ms is not None and max_gap_ms > FRAME_STALL_S * 1000:
            problems.append(  # sticky: stays after frames resume
                f"frames stalled for {max_gap_ms / 1000:.1f} s "
                f"({stats.get('gaps')} gaps, "
                f"~{stats.get('frames_missed')} frames missed)"
            )
        dropped = getattr(self.ttl_emitter, "dropped", None)
        if dropped:
            problems.append(
                f"{dropped} TTL pulses dropped "
                f"({getattr(self.ttl_emitter, 'last_error', '')})"
            )
        if self.frame_callback_errors:
            problems.append(
                f"{self.frame_callback_errors} frame callback errors "
                f"({self.frame_callback_error})"
            )
        info = AcquisitionDebugInfo(
            frames=frames,
            seconds_since_last_frame=since,
            max_frame_gap_ms=max_gap_ms,
            frame_gaps=stats.get("gaps"),
            frames_missed=stats.get("frames_missed"),
            ttl_out_dropped=dropped,
            frame_callback_errors=self.frame_callback_errors,
        )
        return info, problems

    def get_status(self) -> AcquisitionStatusResponse:
        """Current status; camera_error also reports stalled frames and TTL drops."""
        info, problems = self._frame_watchdog()
        errors = [e for e in [self.camera.last_error, *problems] if e]
        status_resp = AcquisitionStatusResponse(
            running=True,  # as we are evidently inside Acq class
            acquisition_uuid=self.session.acquisition_uuid,
            instance_name=self.instance_name,
            status=self.camera.status,
            camera_error="; ".join(errors) or "No error",
            debug_info=info,
        )
        return status_resp

    def get_config(self) -> AcquisitionConfigsResponse:
        """Get acquisition configuration for metadata."""
        config_dict = AcquisitionConfigsResponse(
            running=True,  # evidently
            session=self.session,
            settings=self.settings,
            paths=self.paths,
            camera_config=self.camera_config,
            camera_controls=self.camera.get_metadata(),
        )
        return config_dict

    def write_metadata(self) -> None:
        """Write camera control metadata after warmup"""
        if self.camera is not None:
            control_metadata = self.camera.get_metadata(as_dict=True)
            configs = self.get_config()
            status = self.get_status().to_dict()

            metadata = {
                "timestamp_saved": datetime.now().isoformat(),
                "camera_controls": control_metadata,
                "frozen_controls": dict(getattr(self.camera, "frozen_controls", {})),
                "configs": configs.model_dump(),
                "status": status,
            }
            try:
                with Path(self.paths.debug_acq_meta).open("w") as f:
                    yaml.dump(
                        data=metadata,
                        stream=f,
                        default_flow_style=False,
                        sort_keys=False,
                        allow_unicode=True,
                    )
            except Exception as e:
                print(e)

    def cleanup(self):
        """Release the camera and save whatever the stop path has not saved yet.

        Runs on every exit of the acquisition process (stop, destroy, init failure
        after the camera opened), so the TTL-in edges and emitter log are saved here
        too; the camera's own cleanup saves the frame timestamps.
        """
        self._stop_checkpoint()
        try:
            if self.camera:
                self.write_metadata()
                self.camera.cleanup()
        finally:
            # After the camera stopped, so the emitter log has the last frame pulse
            self._save_ttl_events()
            self._discard_checkpoint()

        self.logger.info("Acquisition cleanup complete")
