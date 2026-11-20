import logging

from rpi_camera_ensemble.acquisition.camera.base import BaseCamera
from rpi_camera_ensemble.config.camera.camera import CameraBackend, CameraConfig


class CameraFactory:
    """Factory for creating camera instances with explicit backend selection."""

    _logger = logging.getLogger("CameraFactory")

    @classmethod
    def get_backend_class(cls, backend: CameraBackend) -> type[BaseCamera]:
        """Get camera implementation class for backend."""
        if backend == CameraBackend.PICAMERA2:
            from rpi_camera_ensemble.acquisition.camera.picamera2_impl import (
                Picamera2Impl,
            )

            return Picamera2Impl
        if backend == CameraBackend.FAKE:
            from rpi_camera_ensemble.acquisition.camera.fake import FakeCamera

            return FakeCamera
        # NOTE: other backends go here
        # elif backend == CameraBackend.PICAMERA:
        #     from .picamera_impl import PiCameraImpl
        #     return PiCameraImpl
        else:
            raise ValueError(f"Unknown backend: {backend}")

    @classmethod
    def create_camera(cls, config: CameraConfig, **kwargs) -> BaseCamera:
        """Create camera instance based on explicit backend config."""
        backend = config.backend
        cls._logger.info(f"Creating camera with backend: {backend.value}")

        try:
            camera_class = cls.get_backend_class(backend)
            camera = camera_class(config, **kwargs)
            cls._logger.info(f"Camera created: {camera.__class__.__name__}")
            return camera
        except ImportError as e:
            raise RuntimeError(f"Backend {backend.value} not available: {e}") from e
        except Exception as e:
            cls._logger.error(f"Failed to create camera: {e}")
            raise

    @classmethod
    def is_backend_available(cls, backend: CameraBackend) -> bool:
        """Check if backend is available."""
        try:
            cls.get_backend_class(backend)
            return True
        except ImportError:
            return False


def create_camera(config: CameraConfig, **kwargs) -> BaseCamera:
    """Convenience function to create camera."""
    return CameraFactory.create_camera(config, **kwargs)
