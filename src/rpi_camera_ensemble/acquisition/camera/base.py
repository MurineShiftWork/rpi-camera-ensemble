import logging
import traceback
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from rpi_camera_ensemble.config.camera.camera import CameraConfig, CameraStatus


class BaseCamera(ABC):
    """Abstract base camera for hardware control with state machine."""

    status: CameraStatus = CameraStatus.UNINITIALIZED
    last_error: str | None = None
    # Image settings in use when recording started ({"frame": ..., "applied": ...})
    frozen_controls: dict[str, Any]

    def __init__(
        self, config: CameraConfig, instance_name: str | None = None, **kwargs
    ) -> None:
        """Initialize camera with config and optional TTL output callback.

        Args:
            config: Camera configuration (CameraConfig.get_camera_params())
        """
        self.config = config
        self.frozen_controls = {}
        self.instance_name = instance_name or "standalone"
        self.logger = logging.getLogger(f"Camera[{self.instance_name}]")

        try:
            self._initialize_hardware()
            self.status = CameraStatus.INITIALIZED
            self.logger.info("Camera initialized successfully")
        except Exception as e:
            self._set_error_state(e)
            raise

    # Abstract methods for camera implementations
    @abstractmethod
    def _initialize_hardware(self):
        """Initialize camera hardware and apply settings."""
        pass

    @abstractmethod
    def _start_preview_impl(self) -> bool:
        """Backend-specific preview start implementation."""
        pass

    @abstractmethod
    def _start_recording_impl(
        self,
        video_path: str | Path,
        ttl_out_path: str | Path | None = None,
    ) -> bool:
        """Backend-specific recording start implementation."""
        pass

    @abstractmethod
    def _stop_impl(self):
        """Backend-specific preview/recording stop implementation."""
        pass

    @abstractmethod
    def _get_metadata_impl(self, as_dict: bool = False) -> dict:
        """Backend-specific metadata get implementation."""
        pass

    @abstractmethod
    def _cleanup_impl(self):
        """Backend-specific cleanup implementation."""
        pass

    # Error handling helper
    def _set_error_state(self, exception: Exception):
        """Set error state and capture traceback."""
        self.status = CameraStatus.ERROR
        self.last_error = (
            f"{type(exception).__name__}: {exception}\n{traceback.format_exc()}"
        )
        self.logger.error(f"Camera error: {exception}")

    # State properties
    @property
    def is_initialized(self) -> bool:
        return self.status == CameraStatus.INITIALIZED

    @property
    def is_previewing(self) -> bool:
        return self.status == CameraStatus.PREVIEWING

    @property
    def is_recording(self) -> bool:
        return self.status == CameraStatus.RECORDING

    @property
    def is_stopped(self) -> bool:
        return self.status == CameraStatus.STOPPED

    @property
    def is_error(self) -> bool:
        return self.status == CameraStatus.ERROR

    # Public interface methods
    def start_preview(self) -> bool:
        """Start camera preview."""
        if self.status not in [CameraStatus.INITIALIZED, CameraStatus.STOPPED]:
            self.logger.warning(f"Cannot start preview from state: {self.status}")
            return False

        try:
            success = self._start_preview_impl()
            if success:
                # Start streaming if configured
                if getattr(self.config, "stream", None) and getattr(
                    self.config.stream, "enabled", False
                ):
                    self._start_preview_impl()
                self.status = CameraStatus.PREVIEWING
                self.logger.info("Preview started")
            return success
        except Exception as e:
            self._set_error_state(e)
            return False

    def start_recording(
        self,
        video_path: Path,
        ttl_out_path: str | Path | None = None,
    ) -> bool:
        """Start video recording."""
        if self.status not in [
            CameraStatus.INITIALIZED,
            CameraStatus.PREVIEWING,
            CameraStatus.STOPPED,
        ]:
            self.logger.warning(f"Cannot start recording from state: {self.status}")
            return False

        try:
            # if not already previewing, then start preview as well
            if self.status != CameraStatus.PREVIEWING:
                self._start_preview_impl()

            success = self._start_recording_impl(
                video_path=video_path,
                ttl_out_path=ttl_out_path,
            )
            if success:
                # Start streaming if configured and not already active
                if (
                    getattr(self.config, "stream", None)
                    and getattr(self.config.stream, "enabled", False)
                    and self.status != CameraStatus.PREVIEWING
                ):
                    self._start_preview_impl()

                self.status = CameraStatus.RECORDING
                self.logger.info(f"Recording started: {video_path}")
            return success
        except Exception as e:
            self._set_error_state(e)
            return False

    def stop(self) -> bool:
        """Stop video recording."""
        if self.status not in [CameraStatus.PREVIEWING, CameraStatus.RECORDING]:
            self.logger.warning(f"Cannot stop recording from state: {self.status}")
            return False

        try:
            self._stop_impl()
            self.status = CameraStatus.STOPPED
            self.logger.info("Recording stopped")
            return True
        except Exception as e:
            self._set_error_state(e)
            return False

    def frame_stats(self) -> dict[str, Any]:
        """Frame count, last frame time (monotonic ns) and gap statistics, if known."""
        return {}

    def capture_frames(
        self, count: int, timeout_s: float
    ) -> list[tuple[int | None, int | None]]:
        """Wait for up to ``count`` frames from the open camera, without recording.

        Returns one ``(sensor_ts_ns, frame_bytes)`` pair per frame that arrived
        within ``timeout_s``; either value is None when the backend cannot read it.
        Nothing is encoded or written, and the pre-encoder callback (the TTL-out
        pulse) is not called.
        """
        raise NotImplementedError(
            f"{type(self).__name__} cannot capture frames without recording"
        )

    def timestamp_rows(self, start: int) -> Any:
        """Frame timestamp rows from row ``start`` on, as an (n, 2) int64 array of
        (sensor_ts, monotonic_ts); None if the backend keeps none. Safe to call from
        another thread while recording."""
        return None

    def get_metadata(self, as_dict: bool = False) -> dict:
        try:
            return self._get_metadata_impl(as_dict=as_dict)
        except Exception as e:
            self._set_error_state(e)
            return {}

    def cleanup(self):
        """Cleanup camera resources."""
        try:
            if self.is_previewing or self.is_recording:
                self.stop()

            self._cleanup_impl()
            self.status = CameraStatus.STOPPED
            self.logger.info("Camera cleanup complete")
        except Exception as e:
            self._set_error_state(e)

    # Context manager
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.cleanup()
