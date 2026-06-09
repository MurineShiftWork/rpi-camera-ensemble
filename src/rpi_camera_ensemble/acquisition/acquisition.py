import logging
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import yaml

from rpi_camera_ensemble.acquisition.camera.factory import create_camera
from rpi_camera_ensemble.config.acquisition import (
    AcquisitionConfigsResponse,
    # AcquisitionDebugInfo,
    AcquisitionPaths,
    AcquisitionSession,
    AcquisitionSettings,
    AcquisitionStatusResponse,
)
from rpi_camera_ensemble.config.camera.camera import CameraConfig
from rpi_camera_ensemble.utils.ttl.emitter import TTLEmitter, TTLEmitterBase
from rpi_camera_ensemble.utils.ttl.receiver import TTLReceiver, TTLReceiverBase


class Acquisition:
    """Acquisition manages Camera & TTL objects"""

    ttl_emitter: TTLEmitter | TTLEmitterBase | None = None
    ttl_receiver: TTLReceiver | TTLReceiverBase | None = None

    def __init__(
        self,
        session: AcquisitionSession,
        settings: AcquisitionSettings,
        paths: AcquisitionPaths,
        camera_config: CameraConfig,
        instance_name: str | None = None,
    ) -> None:
        # Inputs
        self.session: AcquisitionSession = session
        self.settings: AcquisitionSettings = settings
        self.paths: AcquisitionPaths = paths
        self.camera_config: CameraConfig = camera_config
        self.instance_name: str = instance_name or "standalone"
        self.logger = logging.getLogger(f"Acquisition[{self.instance_name}]")

        # General settings
        # TODO: max_recording_duration_sec limit for Acquisition shutdown not implemented  # noqa: E501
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
            )

            # wrapper to ignore encoder args
            def pre_encoder_callback(*args, **kwargs):
                self.ttl_emitter.emit()

            camera_init_args["pre_encoder_callback"] = pre_encoder_callback

        if self.camera_config.ttl.in_pin is not None:
            self.ttl_receiver = TTLReceiver(
                library=self.camera_config.ttl.library,
                pin=self.camera_config.ttl.in_pin,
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

        success = self.camera.start_recording(
            video_path=self.paths.video,
            ttl_out_path=self.paths.ttl_out,
        )
        if not success:
            raise RuntimeError("Camera recording failed to start")

        self.logger.info(
            f"Recording started (session: {self.session.acquisition_uuid})"
        )
        return self.session.acquisition_uuid

    def stop(self, acquisition_uuid: UUID | str) -> bool:
        """Stop recording and save data."""
        if isinstance(acquisition_uuid, str):
            acquisition_uuid = UUID(acquisition_uuid)

        # Validate session ID to protect acquisition
        if acquisition_uuid and acquisition_uuid != self.session.acquisition_uuid:
            self.logger.error(
                f"Acquisition uuid mismtach "
                f"[{acquisition_uuid} != {self.session.acquisition_uuid}]"
            )
            return False

        if not self.camera.is_previewing and not self.camera.is_recording:
            self.logger.warning(
                f"Acquisition stop called but status '{self.camera.status.value}'"
            )
            return False

        # Stop camera
        success = self.camera.stop()
        if not success:
            self.logger.error("Acquisition stop failed at camera stop")
            return False

        # Save TTL timestamps and metadata
        if self.ttl_emitter is not None:
            self.ttl_emitter.save_events(filepath=self.paths.debug_ttl_emitter)
        if self.ttl_receiver is not None:
            self.ttl_receiver.stop_recording()
            self.ttl_receiver.save_events(
                filepath=self.paths.ttl_in,
            )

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

    def get_status(self) -> AcquisitionStatusResponse:
        """Get current acquisition status."""
        status_resp = AcquisitionStatusResponse(
            running=True,  # as we are evidently inside Acq class
            acquisition_uuid=self.session.acquisition_uuid,
            instance_name=self.instance_name,
            status=self.camera.status,
            camera_error=self.camera.last_error or "No error",
            # TODO: add actual framerate, or submodel for debug info,
            #  or print total frames from ttl emitter
            # debug_info=AcquisitionDebugInfo(actual_framerate=FPS),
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
        """Cleanup acquisition resources."""
        if self.camera:
            # stop TTL listening + stop recording if active
            if self.ttl_receiver is not None and self.ttl_receiver.is_recording():
                self.ttl_receiver.stop_recording()

            self.write_metadata()
            self.camera.cleanup()

        self.logger.info("Acquisition cleanup complete")
