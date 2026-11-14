import logging
import multiprocessing as mp
import multiprocessing.synchronize
import time
import traceback
from collections.abc import Callable
from logging.handlers import QueueHandler
from uuid import UUID

from rpi_camera_ensemble.acquisition.acquisition import Acquisition, UUIDMismatchError
from rpi_camera_ensemble.acquisition.process.models import (
    UUID_MISMATCH,
    AcquisitionCommand,
)
from rpi_camera_ensemble.config.acquisition import (
    AcquisitionPaths,
    AgentAcquisitionRequest,
)


class AcquisitionProcess(mp.Process):
    """mp.Process for managing camera acquisition."""

    instance_name: str
    acquisition_request: AgentAcquisitionRequest
    acquisition_paths: AcquisitionPaths

    stop_signal: mp.synchronize.Event
    command_queue: mp.Queue
    response_queue: mp.Queue
    log_queue: mp.Queue
    log_level: int | str
    logger: logging.Logger

    command_handlers: dict[str, Callable]
    acquisition: Acquisition | None = None

    def __init__(
        self,
        instance_name: str,
        acquisition_request: AgentAcquisitionRequest,
        acquisition_paths: AcquisitionPaths,
        # Queues
        command_queue: mp.Queue,
        response_queue: mp.Queue,
        log_queue: mp.Queue,
        log_level: int | str = "DEBUG",
    ):
        super().__init__()
        # Per instance: one Event on the class would stay set after the first stop and
        # end every later acquisition process of the same agent at once.
        self.stop_signal = mp.Event()
        # Inputs
        self.instance_name: str = instance_name
        self.acquisition_request: AgentAcquisitionRequest = acquisition_request
        self.acquisition_paths: AcquisitionPaths = acquisition_paths
        # Queues
        self.command_queue = command_queue
        self.response_queue = response_queue
        self.log_queue = log_queue
        self.log_level: int | str = log_level

    # Init / loop
    def setup_process_logging(self) -> None:
        """Setup logging to use the process log queue."""
        # Attach QueueHandler to root logger
        root = logging.getLogger()
        # Clear existing handlers
        for handler in root.handlers[:]:
            root.removeHandler(handler)

        # Add queue handler
        queue_handler = QueueHandler(self.log_queue)
        root.addHandler(queue_handler)
        root.setLevel(self.log_level)
        logging.info("Process logging configured")

        # Use named logger for AcquisitionProcess
        self.logger = logging.getLogger(f"[AcquisitionProcess: {self.instance_name}]")
        self.logger.setLevel(self.log_level)

    def setup_handlers(self) -> None:
        """Setup command handlers."""
        self.command_handlers: dict[str, Callable] = {
            "start_preview": self.handle_start_preview,
            "start_recording": self.handle_start_recording,
            "stop": self.handle_stop,
            "get_status": self.handle_get_status,
            "get_config": self.handle_get_config,
        }
        self.logger.info("Setup commands")

    def on_start(self) -> None:
        """Initialize acquisition when process starts."""
        try:
            self.acquisition = Acquisition(
                session=self.acquisition_request.session,
                settings=self.acquisition_request.settings,
                paths=self.acquisition_paths,
                camera_config=self.acquisition_request.camera_config,
                instance_name=self.instance_name,
            )
            self.logger.info("Acquisition initialized successfully")
            self._reply(True)
        except Exception as e:
            self.logger.error(f"Failed to initialize acquisition: {e}")
            self.logger.debug(f"Stack trace: {traceback.format_exc()}")
            self._reply(False, f"Failed to initialize acquisition: {e}")
            self.stop_signal.set()  # nothing to serve without an acquisition

    def on_shutdown(self) -> None:
        """Cleanup acquisition on process shutdown."""
        if self.acquisition:
            try:
                self.acquisition.cleanup()
                self.logger.info("Acquisition cleaned up")
            except Exception as e:
                self.logger.error(f"Acquisition cleanup error: {e}")

    def run(self) -> None:
        """Main process loop."""
        self.setup_process_logging()
        self.setup_handlers()
        self.on_start()

        while not self.stop_signal.is_set():
            try:
                # Check for commands
                if not self.command_queue.empty():
                    command_msg = self.command_queue.get()
                    command_msg = AcquisitionCommand.model_validate_json(command_msg)

                    handler = self.command_handlers.get(command_msg.command, None)
                    if handler:
                        self.logger.info("Handling command %s", command_msg.command)
                        handler(**command_msg.params)
                    else:
                        self.logger.warning(f"Unknown command: {command_msg.command}")

                # Process step: sleep briefly to avoid busy wait
                time.sleep(0.1)

            except Exception as e:
                self.logger.error(f"Error in process loop: {e}")
                self.logger.debug(f"Stack trace: {traceback.format_exc()}")

        self.on_shutdown()

    # Command handlers
    def _reply(
        self, success: bool, error: str | None = None, error_code: str | None = None
    ) -> None:
        """Answer the manager's pending request (init or a command)."""
        reply = {"success": success, "error": error}
        if error_code is not None:
            reply["error_code"] = error_code
        self.response_queue.put(reply)

    def handle_start_preview(self, **params) -> None:
        """Handle start preview command."""
        if not self.acquisition:
            self.logger.info("Acquisition not initialized, so cannot start preview")
            self._reply(False, "acquisition not initialized")
            return

        try:
            if not self.acquisition.start_preview():
                raise RuntimeError(self.acquisition.camera.last_error or "camera")
            self.logger.info("Preview started successfully")
            self._reply(True)
        except Exception as e:
            self.logger.info(f"Failed to start preview: {e}")
            self._reply(False, f"Failed to start preview: {e}")

    def handle_start_recording(self, **params) -> None:
        """Handle start recording command."""
        if not self.acquisition:
            self.logger.info("Acquisition not initialized, so cannot start recording")
            self._reply(False, "acquisition not initialized")
            return

        try:
            acquisition_uuid = self.acquisition.start_recording()
            if acquisition_uuid is None:
                raise RuntimeError("no acquisition UUID")
            self.logger.info("Recording started successfully")
            self._reply(True)
        except Exception as e:
            self.logger.error(f"Failed to start recording: {e}")
            self._reply(False, f"Failed to start recording: {e}")

    def handle_stop(self, acquisition_uuid: str | UUID | None = None, **params) -> None:
        """Handle stop command."""
        if not self.acquisition:
            self.logger.info("Acquisition not initialized, so cannot stop")
            self._reply(False, "acquisition not initialized")
            return

        if acquisition_uuid is None:
            self.logger.info("Acquisition stop called without acquisition_uuid")
            self._reply(False, "stop needs the acquisition_uuid")
            return

        try:
            success = self.acquisition.stop(acquisition_uuid=acquisition_uuid)
        except UUIDMismatchError as e:
            # Not this session's stop: keep running and recording
            self.logger.error(f"Stop rejected: {e}")
            self._reply(False, f"Stop rejected: {e}", error_code=UUID_MISMATCH)
            return
        except Exception as e:
            self.logger.error(f"Recording stop error: {e}")
            self.stop_signal.set()
            self._reply(False, f"Recording stop error: {e}")
            return

        # A stop with the right UUID ends the session whatever the camera did: the
        # files are saved and the process exits, freeing the camera for the next init.
        self.stop_signal.set()
        if success:
            self.logger.info("Recording stopped")
            self._reply(True)
        else:
            camera = self.acquisition.camera
            error = camera.last_error or f"camera was '{camera.status.value}'"
            self.logger.error(f"Stop finished with an error: {error}")
            self._reply(False, f"Failed to stop: {error}")

    def handle_get_status(self, **params) -> None:
        """Handle status request."""
        if self.acquisition is not None:
            status = self.acquisition.get_status().model_dump(mode="json")
            self.response_queue.put(status)
            self.logger.info(f"Acquisition status: {status}")

    def handle_get_config(self, **params) -> None:
        """Handle config request."""
        if self.acquisition is not None:
            config = self.acquisition.get_config().model_dump(mode="json")
            self.response_queue.put(config)
            self.logger.info(f"Config retrieved: {config}")
