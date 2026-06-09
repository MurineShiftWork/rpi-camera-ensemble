import logging
import multiprocessing as mp
import threading
import time
from queue import Empty
from uuid import UUID

from rpi_camera_ensemble.acquisition.process.models import AcquisitionCommand
from rpi_camera_ensemble.acquisition.process.process import AcquisitionProcess
from rpi_camera_ensemble.config.acquisition import (
    AcquisitionConfigsResponse,
    AcquisitionPaths,
    AcquisitionStatusResponse,
    AgentAcquisitionRequest,
)


class AcquisitionProcessManager:
    """Manages lifecycle of acquisition processes."""

    def __init__(self, instance_name: str):
        self._instance_name = instance_name

        self._process: AcquisitionProcess | None = None
        self._command_queue: mp.Queue | None = None
        self._response_queue: mp.Queue | None = None  # For status responses
        self._log_queue: mp.Queue | None = None

        self._log_thread: threading.Thread | None = None
        self._stop_log_thread = threading.Event()
        self._lock = threading.Lock()

        self._logger = logging.getLogger(f"[{self.__class__.__name__}]")
        self._acq_logger = logging.getLogger("[AcquisitionProcess]")
        self._acq_logger.setLevel(
            logging.DEBUG
        )  # TODO: both have no specific log level?

    # PROPS
    @property
    def is_running(self) -> bool:
        return self._process is not None and self._process.is_alive()

    # COMMS
    def _log_reader(self) -> None:
        while not self._stop_log_thread.is_set():
            try:
                if self._log_queue is not None:
                    record: logging.LogRecord = self._log_queue.get(timeout=0.5)
                    self._acq_logger.handle(record)
            except Empty:
                continue

    def _send_command(self, command: AcquisitionCommand) -> None:
        if self._command_queue is None:
            self._logger.warning(
                f"Attempted command '{command.command}', but no active process"
            )

        if self._command_queue is None:
            self._logger.warning(
                f"Tried sending command '{command.command}', but no active process"
            )
            return

        self._command_queue.put(command.model_dump_json())
        self._logger.debug(f"Sent command '{command.command}'")

    def _clear_response_queue(self):
        # Clear any stale responses
        while not self._response_queue.empty():
            try:
                if self._response_queue is not None:
                    self._response_queue.get_nowait()
            except Empty:
                break

    # CREATE/DESTROY PROCESS
    def create_process(
        self,
        acquisition_request: AgentAcquisitionRequest,
        acquisition_paths: AcquisitionPaths,
    ) -> bool:
        with self._lock:
            if self._process is not None:
                self._logger.info("Process already exists")
                return False

            self._command_queue = mp.Queue()
            self._response_queue = mp.Queue()
            self._log_queue = mp.Queue()

            # Logging
            self._stop_log_thread.clear()
            self._log_thread = threading.Thread(target=self._log_reader, daemon=True)
            self._log_thread.start()

            # Create and start process
            self._process = AcquisitionProcess(
                instance_name=self._instance_name,
                acquisition_request=acquisition_request,
                acquisition_paths=acquisition_paths,
                # Queues
                command_queue=self._command_queue,
                response_queue=self._response_queue,
                log_queue=self._log_queue,
            )
            self._process.start()

            self._logger.info("Acquisition process started")
            return True

    def destroy_process(self, timeout: float = 2) -> bool:
        with self._lock:
            if self._process is None:
                return False

            self._process.stop_signal.set()
            self._process.join(timeout=timeout)

            if self._process.is_alive():
                self._logger.warning("Process did not exit gracefully, terminating")
                self._process.terminate()
                self._process.join(timeout=1)

            self._stop_log_thread.set()
            if self._log_thread:
                self._log_thread.join(timeout=1)

            self._process = None
            self._command_queue = None
            self._response_queue = None
            self._log_queue = None
            self._log_thread = None

            self._logger.info("Acquisition process destroyed")
            return True

    # COMMANDS TO PROCESS
    def get_status(self, timeout: float = 2) -> AcquisitionStatusResponse:
        """Request status from process and wait for response."""
        if not self.is_running:
            return AcquisitionStatusResponse(running=False, acquisition_uuid=None)

        self._clear_response_queue()
        self._send_command(AcquisitionCommand(command="get_status"))

        try:
            if self._response_queue is not None:
                status_dict = self._response_queue.get(timeout=timeout)
                return AcquisitionStatusResponse.model_validate(status_dict)

            return AcquisitionStatusResponse(
                running=False,
                acquisition_uuid=None,
                response_error="No queue object, acquisition not running?",
            )
        except Empty:
            return AcquisitionStatusResponse(
                running=False,
                acquisition_uuid=None,
                response_error="Timeout, acquisition not running?",
            )

    def get_config(self, timeout: float = 2) -> AcquisitionConfigsResponse:
        if not self.is_running:
            return AcquisitionConfigsResponse(running=False)

        self._clear_response_queue()
        self._send_command(AcquisitionCommand(command="get_config"))

        try:
            if self._response_queue is not None:
                config_dict = self._response_queue.get(timeout=timeout)
                return AcquisitionConfigsResponse.model_validate(config_dict)

            return AcquisitionConfigsResponse(
                running=False,
                response_error="No queue object, acquisition not running?",
            )
        except Empty:
            return AcquisitionConfigsResponse(
                running=False, response_error="Timeout, acquisition not running?"
            )

    def get_acquisition_uuid(self) -> UUID | str | None:
        status = self.get_status()
        return status.acquisition_uuid

    def start_preview(self) -> None:
        self._send_command(AcquisitionCommand(command="start_preview"))

    def start_recording(self) -> None:
        self._send_command(AcquisitionCommand(command="start_recording"))

    def stop_acquisition(self, acquisition_uuid: str | UUID) -> bool:
        self._send_command(
            AcquisitionCommand(
                command="stop",
                params={"acquisition_uuid": acquisition_uuid},
            )
        )
        time.sleep(1)  # TODO: make sure files are closed
        success = self.destroy_process()
        return success
