import logging
import multiprocessing as mp
import threading
from queue import Empty
from typing import Any
from uuid import UUID

from rpi_camera_ensemble.acquisition.process.models import (
    ACQUISITION_FAILED,
    UUID_MISMATCH,
    WRONG_STATE,
    AcquisitionCommand,
    CommandReply,
    failed_reply,
    ok_reply,
)
from rpi_camera_ensemble.acquisition.process.process import AcquisitionProcess
from rpi_camera_ensemble.config.acquisition import (
    AcquisitionConfigsResponse,
    AcquisitionPaths,
    AcquisitionStatusResponse,
    AgentAcquisitionRequest,
)

# Seconds to wait for the acquisition process: camera init (incl. warmup), a
# preview/record command, and a stop (encoder flush and file saves).
INIT_TIMEOUT_S = 30.0
COMMAND_TIMEOUT_S = 10.0
STOP_TIMEOUT_S = 20.0
# Seconds for the process to exit after its stop signal: cleanup releases the camera
# and saves frame timestamps and TTL files, so a short join would kill it mid-save.
# Then SIGTERM, then SIGKILL, each with KILL_JOIN_S to take effect.
DESTROY_TIMEOUT_S = 15.0
KILL_JOIN_S = 2.0


class AcquisitionProcessManager:
    """Manages lifecycle of acquisition processes."""

    def __init__(self, instance_name: str):
        self._instance_name = instance_name

        self._process: AcquisitionProcess | None = None
        # Session UUID of the process, and whether its init has succeeded
        self._acquisition_uuid: str | None = None
        self._initialized = False
        self._command_queue: mp.Queue | None = None
        self._response_queue: mp.Queue | None = None  # For status responses
        self._log_queue: mp.Queue | None = None

        self._log_thread: threading.Thread | None = None
        self._stop_log_thread = threading.Event()
        self._lock = threading.Lock()
        self._request_lock = threading.Lock()

        self._logger = logging.getLogger(f"[{self.__class__.__name__}]")
        self._acq_logger = logging.getLogger("[AcquisitionProcess]")
        self._acq_logger.setLevel(
            logging.DEBUG
        )  # TODO: both have no specific log level?

    # PROPS
    @property
    def is_running(self) -> bool:
        return self._process is not None and self._process.is_alive()

    def is_live_acquisition(self, acquisition_uuid: str | UUID) -> bool:
        """True if the process for this session UUID is alive and initialized."""
        return (
            self._initialized
            and self._acquisition_uuid == str(acquisition_uuid)
            and self.is_running
        )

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
        while self._response_queue is not None and not self._response_queue.empty():
            try:
                if self._response_queue is not None:
                    self._response_queue.get_nowait()
            except Empty:
                break

    def _exit_code(self) -> int | None:
        """Exit code if the process exists but is no longer alive, else None."""
        if self._process is None or self._process.is_alive():
            return None
        return self._process.exitcode

    def _died_message(self) -> str:
        return (
            f"acquisition process exited unexpectedly (exit code {self._exit_code()}); "
            "frame timestamps and TTL files may be missing"
        )

    def _request(
        self, command: AcquisitionCommand, timeout: float
    ) -> dict[str, Any] | None:
        """Send a command and wait for the process's reply; None on timeout."""
        with self._request_lock:
            self._clear_response_queue()
            self._send_command(command)
            if self._response_queue is None:
                return None
            try:
                return self._response_queue.get(timeout=timeout)
            except Empty:
                return None

    # CREATE/DESTROY PROCESS
    def create_process(
        self,
        acquisition_request: AgentAcquisitionRequest,
        acquisition_paths: AcquisitionPaths,
        init_timeout: float = INIT_TIMEOUT_S,
    ) -> CommandReply:
        """Start the acquisition process and wait until it reports its init result.

        Init is idempotent per session UUID: a repeated init for the live, initialized
        acquisition succeeds and leaves it as it is (a conductor retrying a partial
        ensemble init). Any other init while a process exists fails.
        """
        acquisition_uuid = str(acquisition_request.session.acquisition_uuid)
        with self._lock:
            if self._process is not None:
                if self.is_live_acquisition(acquisition_uuid):
                    self._logger.info(
                        f"Acquisition {acquisition_uuid} already initialized; "
                        "keeping it"
                    )
                    return ok_reply()
                self._logger.info("Process already exists")
                return failed_reply(
                    "an acquisition process already exists", WRONG_STATE
                )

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
            self._acquisition_uuid = acquisition_uuid
            self._initialized = False
            self._logger.info("Acquisition process started")

        try:
            reply = self._response_queue.get(timeout=init_timeout)
        except Empty:
            reply = {
                "success": False,
                "error": f"acquisition did not initialize within {init_timeout} s",
            }
        if not reply.get("success"):
            self.destroy_process()
            return failed_reply(
                reply.get("error") or "acquisition init failed",
                reply.get("error_code") or ACQUISITION_FAILED,
            )
        self._initialized = True
        return ok_reply()

    def destroy_process(self, timeout: float = DESTROY_TIMEOUT_S) -> bool:
        """Signal the process to stop, wait for it, and escalate to terminate and kill.

        Returns:
            True when the process is gone; False when there was none, or when it is
            still alive after SIGKILL (e.g. stuck in the kernel on the camera). Such
            a process is kept, with its pid, so status reports it and no second
            process is started against a camera that is still held.
        """
        with self._lock:
            if self._process is None:
                return False

            process = self._process
            process.stop_signal.set()
            process.join(timeout=timeout)

            if process.is_alive():
                self._logger.warning(
                    f"Process {process.pid} did not exit within {timeout} s, "
                    "terminating"
                )
                process.terminate()
                process.join(timeout=KILL_JOIN_S)
            if process.is_alive():
                self._logger.warning(f"Process {process.pid} ignored SIGTERM, killing")
                process.kill()
                process.join(timeout=KILL_JOIN_S)
            if process.is_alive():
                self._logger.error(
                    f"Acquisition process {process.pid} still alive after SIGKILL; "
                    "keeping it registered"
                )
                return False

            self._stop_log_thread.set()
            if self._log_thread:
                self._log_thread.join(timeout=1)

            self._process = None
            self._acquisition_uuid = None
            self._initialized = False
            self._command_queue = None
            self._response_queue = None
            self._log_queue = None
            self._log_thread = None

            self._logger.info(
                f"Acquisition process destroyed (exit code {process.exitcode})"
            )
            return True

    # COMMANDS TO PROCESS
    def get_status(self, timeout: float = 2) -> AcquisitionStatusResponse:
        """Request status from process and wait for response."""
        if self._process is None:
            return AcquisitionStatusResponse(running=False, acquisition_uuid=None)
        if self._exit_code() is not None:
            return AcquisitionStatusResponse(
                running=False, response_error=self._died_message()
            )

        reply = self._request(AcquisitionCommand(command="get_status"), timeout)
        if reply is None:
            return AcquisitionStatusResponse(
                running=True,
                response_error=(
                    f"acquisition process alive but not responding ({timeout} s)"
                ),
            )
        return AcquisitionStatusResponse.model_validate(reply)

    def get_config(self, timeout: float = 2) -> AcquisitionConfigsResponse:
        if self._process is None:
            return AcquisitionConfigsResponse(running=False)
        if self._exit_code() is not None:
            return AcquisitionConfigsResponse(
                running=False, response_error=self._died_message()
            )

        reply = self._request(AcquisitionCommand(command="get_config"), timeout)
        if reply is None:
            return AcquisitionConfigsResponse(
                running=False, response_error="Timeout, acquisition not responding"
            )
        return AcquisitionConfigsResponse.model_validate(reply)

    def get_acquisition_uuid(self) -> UUID | str | None:
        status = self.get_status()
        return status.acquisition_uuid

    def _command(self, name: str, timeout: float, **params: Any) -> CommandReply:
        if self._process is None:
            return failed_reply("no acquisition process (init first)", WRONG_STATE)
        if self._exit_code() is not None:
            return failed_reply(self._died_message(), ACQUISITION_FAILED)
        reply = self._request(AcquisitionCommand(command=name, params=params), timeout)
        if reply is None:
            return failed_reply(
                f"no reply to '{name}' within {timeout} s", ACQUISITION_FAILED
            )
        return _from_process(reply)

    def start_preview(self) -> CommandReply:
        return self._command("start_preview", COMMAND_TIMEOUT_S)

    def start_recording(self) -> CommandReply:
        return self._command("start_recording", COMMAND_TIMEOUT_S)

    def stop_acquisition_reply(self, acquisition_uuid: str | UUID) -> CommandReply:
        """Stop and save; `error_code` is set whenever the stop failed.

        A stop naming another session's UUID is rejected by the process with
        `error_code` `UUID_MISMATCH` ("uuid_mismatch"); the process is left running
        and recording. Any other outcome ends the process: after its reply (it saves
        and exits by itself), or when it is dead or does not reply in time.
        """
        if self._process is None:
            return failed_reply("no acquisition process", WRONG_STATE)
        if self._exit_code() is not None:
            died = self._died_message()
            self.destroy_process()
            return failed_reply(died, ACQUISITION_FAILED)

        reply = self._request(
            AcquisitionCommand(
                command="stop", params={"acquisition_uuid": str(acquisition_uuid)}
            ),
            STOP_TIMEOUT_S,
        )
        if reply is not None and reply.get("error_code") == UUID_MISMATCH:
            return failed_reply(reply.get("error"), UUID_MISMATCH)

        if reply is None:
            result = failed_reply(
                f"no reply to 'stop' within {STOP_TIMEOUT_S} s", ACQUISITION_FAILED
            )
        else:
            result = _from_process(reply)
        process = self._process
        if not self.destroy_process() and process is not None and process.is_alive():
            result["success"] = False
            result["error_code"] = ACQUISITION_FAILED
            result["error"] = "; ".join(
                e
                for e in (
                    result["error"],
                    f"acquisition process {process.pid} did not exit and is still "
                    "alive",
                )
                if e
            )
        return result

    def stop_acquisition(self, acquisition_uuid: str | UUID) -> tuple[bool, str | None]:
        """Stop and save; reports a process that had already died instead of success.

        See `stop_acquisition_reply`, which also returns the `error_code`.
        """
        reply = self.stop_acquisition_reply(acquisition_uuid)
        return bool(reply["success"]), reply.get("error")


def _from_process(reply: dict[str, Any]) -> CommandReply:
    """A process command reply as a `CommandReply`; failures default to
    `ACQUISITION_FAILED` when the process sent no code."""
    if reply.get("success"):
        return ok_reply()
    return failed_reply(
        reply.get("error"), reply.get("error_code") or ACQUISITION_FAILED
    )
