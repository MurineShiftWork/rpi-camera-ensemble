import logging
import multiprocessing as mp
import threading
import time
from datetime import datetime
from queue import Empty
from typing import Any
from uuid import UUID

from rpi_camera_ensemble.acquisition.process.models import (
    ACQUISITION_FAILED,
    INIT_REQUEST_ID,
    NO_FRAMES,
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
    AgentState,
    LastSession,
    SessionResult,
)
from rpi_camera_ensemble.config.camera.camera import CameraStatus
from rpi_camera_ensemble.config.selftest import AgentSelftestRequest, SelftestResult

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
# A status snapshot older than this means the process is stuck (it publishes one
# every HEARTBEAT_S while it loops; a stop that flushes the encoder may take longer).
HEARTBEAT_STALE_S = 5.0
# Seconds between checks of the recording time against max_recording_duration_sec.
DURATION_CHECK_S = 1.0


class AcquisitionProcessManager:
    """Manages lifecycle of acquisition processes."""

    def __init__(self, instance_name: str):
        self._instance_name = instance_name

        self._process: AcquisitionProcess | None = None
        # Session UUID of the process, and whether its init has succeeded
        self._acquisition_uuid: str | None = None
        self._initialized = False
        # The transition in flight ("init", "stop"), and a process that did not
        # exit after SIGKILL; with the process's own phase they give `state`
        self._in_flight: str | None = None
        self._stuck = False
        # The record of the latest acquisition, kept after its process has gone
        self._session: LastSession | None = None
        # The result of the latest selftest; a selftest never touches `_session`
        self._selftest: SelftestResult | None = None
        # Recording limit of the current acquisition and when its recording started
        self._max_recording_s: float | None = None
        self._recording_since: float | None = None
        self._duration_thread: threading.Thread | None = None
        self._command_queue: mp.Queue | None = None
        self._response_queue: mp.Queue | None = None  # command replies
        self._status_queue: mp.Queue | None = None  # status heartbeats
        self._log_queue: mp.Queue | None = None
        # Latest status heartbeat and when it arrived (time.monotonic)
        self._snapshot: dict[str, Any] | None = None
        self._snapshot_at: float | None = None

        self._log_thread: threading.Thread | None = None
        self._status_thread: threading.Thread | None = None
        self._stop_log_thread = threading.Event()
        # The transition lock: every change of process, state and session record
        # (API threads, the duration thread, the signal handler) holds it. Reentrant,
        # because a stop or a failed init destroys the process inside it. Status
        # reads never take it.
        self._lock = threading.RLock()
        self._request_lock = threading.Lock()
        # The reply that ended the latest session, repeated to a later stop for it
        self._session_reply: CommandReply | None = None

        self._logger = logging.getLogger(f"[{self.__class__.__name__}]")
        self._acq_logger = logging.getLogger("[AcquisitionProcess]")
        self._acq_logger.setLevel(
            logging.DEBUG
        )  # TODO: both have no specific log level?

    # PROPS
    @property
    def state(self) -> AgentState:
        """The agent state, derived on each read; the manager stores none of its own.

        From, in order: whether a process exists, whether it is dead or stuck
        (``failed``), the transition in flight (``initializing``, ``stopping``),
        and the camera phase the process publishes in every status heartbeat. A
        camera in ``error`` is ``failed``, also mid-recording.
        """
        if self._process is None:
            return AgentState.IDLE
        if self._stuck or self._exit_code() is not None:
            return AgentState.FAILED
        if self._in_flight == "stop":
            return AgentState.STOPPING
        if self._in_flight == "init" or not self._initialized:
            return AgentState.INITIALIZING
        snapshot = self._snapshot
        phase = snapshot.get("status") if snapshot is not None else None
        return _STATE_BY_PHASE.get(phase or "", AgentState.READY)

    @property
    def last_session(self) -> LastSession | None:
        return self._session

    @property
    def last_selftest(self) -> SelftestResult | None:
        return self._selftest

    def _end_session(
        self,
        result: SessionResult,
        reason: str,
        reply: CommandReply,
        error: str | None = None,
    ) -> None:
        """Close the session record; the only writer of its outcome, first close wins.

        ``reply`` is what a later stop for this session gets, and decides ``saved``:
        the stop saved the files when it succeeded or found no frames. ``error``
        defaults to the reply's error.
        """
        if self._session is not None and self._session.ended is None:
            self._session.ended = datetime.now()
            self._session.result = result
            self._session.reason = reason
            self._session.saved = reply["success"] or reply["error_code"] == NO_FRAMES
            self._session.error = error if error is not None else reply["error"]
            self._session_reply = reply

    def _ended_session_reply(self, acquisition_uuid: str | UUID) -> CommandReply | None:
        """The reply that ended the latest session, if it is ``acquisition_uuid``'s."""
        session = self._session
        if (
            session is None
            or session.ended is None
            or self._session_reply is None
            or str(session.acquisition_uuid) != str(acquisition_uuid)
        ):
            return None
        return self._session_reply.copy()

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

    def _status_reader(self, queue: mp.Queue) -> None:
        """Keep the latest status heartbeat of the process."""
        while not self._stop_log_thread.is_set():
            try:
                snapshot = queue.get(timeout=0.5)
            except Empty:
                continue
            except (EOFError, OSError, ValueError):
                return
            self._snapshot, self._snapshot_at = snapshot, time.monotonic()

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
        """Send a command and wait for its reply; None on timeout.

        Replies carry the command's `request_id`. One with another id is the late
        reply to an earlier command that timed out, and is dropped.
        """
        return self._await_reply(command.request_id, timeout, command)

    def _await_reply(
        self,
        request_id: str,
        timeout: float,
        command: AcquisitionCommand | None = None,
    ) -> dict[str, Any] | None:
        with self._request_lock:
            if command is not None:
                self._send_command(command)
            queue = self._response_queue
            if queue is None:
                return None
            deadline = time.monotonic() + timeout
            while (remaining := deadline - time.monotonic()) > 0:
                try:
                    reply = queue.get(timeout=remaining)
                except Empty:
                    return None
                if reply.get("request_id") == request_id:
                    status = reply.pop("status", None)
                    if status is not None:
                        self._snapshot, self._snapshot_at = status, time.monotonic()
                    return reply
                self._logger.warning(
                    f"Dropped a late reply to request {reply.get('request_id')!r} "
                    f"(waiting for {request_id!r})"
                )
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
        ensemble init). Any other init while a process exists fails. The transition
        lock is held until the init result, so no other transition interleaves.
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

            self._spawn(
                acquisition_request=acquisition_request,
                acquisition_paths=acquisition_paths,
            )
            self._acquisition_uuid = acquisition_uuid
            self._initialized = False
            self._in_flight = "init"
            settings = acquisition_request.settings
            self._max_recording_s = settings.max_recording_duration_sec
            self._recording_since = None
            self._session = LastSession(
                acquisition_uuid=acquisition_request.session.acquisition_uuid,
                acquisition_name=acquisition_request.session.acquisition_name,
                started=datetime.now(),
            )
            self._session_reply = None
            self._logger.info("Acquisition process started")

            # Under the lock: a stop or reset sent during init waits for its outcome
            try:
                reply = self._await_reply(INIT_REQUEST_ID, init_timeout)
            finally:
                self._in_flight = None
            if reply is None:
                reply = {
                    "success": False,
                    "error": f"acquisition did not initialize within {init_timeout} s",
                }
            if not reply.get("success"):
                failed = failed_reply(
                    reply.get("error") or "acquisition init failed",
                    reply.get("error_code") or ACQUISITION_FAILED,
                )
                self._end_session(SessionResult.FAILED, "init", failed)
                self.destroy_process()
                return failed
            self._initialized = True
            return ok_reply()

    def _spawn(self, **process_args: Any) -> None:
        """Start an acquisition process with fresh queues and its reader threads.

        Called under the transition lock with no process registered.
        """
        self._command_queue = mp.Queue()
        self._response_queue = mp.Queue()
        self._status_queue = mp.Queue()
        self._log_queue = mp.Queue()
        self._snapshot = self._snapshot_at = None

        # Logging and status heartbeats
        self._stop_log_thread.clear()
        self._log_thread = threading.Thread(target=self._log_reader, daemon=True)
        self._log_thread.start()
        self._status_thread = threading.Thread(
            target=self._status_reader, args=(self._status_queue,), daemon=True
        )
        self._status_thread.start()

        self._process = AcquisitionProcess(
            instance_name=self._instance_name,
            command_queue=self._command_queue,
            response_queue=self._response_queue,
            log_queue=self._log_queue,
            status_queue=self._status_queue,
            **process_args,
        )
        self._process.start()

    def selftest(
        self,
        request: AgentSelftestRequest,
        init_timeout: float = INIT_TIMEOUT_S,
    ) -> tuple[CommandReply, SelftestResult | None]:
        """Run the camera selftest in an acquisition process and record its result.

        Refused (``wrong_state``, no result) while any acquisition process exists:
        a session, or a failed process that needs a reset. Otherwise the process
        opens the camera, checks a burst of frames, closes it and exits; it is
        destroyed here whatever happened. The result is kept as ``last_selftest``;
        ``last_session`` is not touched. Any failure, an exception included, is a
        failed result. Holds the transition lock throughout, so no init
        interleaves; the agent state reads ``initializing`` meanwhile.
        """
        with self._lock:
            if self._process is not None:
                return (
                    failed_reply(
                        f"an acquisition process exists (agent {self.state}); "
                        "the selftest needs the camera free",
                        WRONG_STATE,
                    ),
                    None,
                )
            started = datetime.now()
            try:
                result = self._run_selftest(request, init_timeout)
            except Exception as e:  # noqa: BLE001 - never a passed selftest
                self._logger.exception("Selftest failed")
                result = SelftestResult(
                    reason=f"{type(e).__name__}: {e}", error_code=ACQUISITION_FAILED
                )
            finally:
                if self._process is not None:
                    process = self._process
                    if not self.destroy_process():
                        result = SelftestResult(
                            reason=f"selftest process {process.pid} is still alive "
                            "after SIGKILL",
                            error_code=ACQUISITION_FAILED,
                        )
            result.started = result.started or started
            result.ended = result.ended or datetime.now()
            result.frames_requested = result.frames_requested or request.frames
            if result.ok:
                result.reason = result.error_code = None
            self._selftest = result
            if result.ok:
                return ok_reply(), result
            return (
                failed_reply(result.reason, result.error_code or ACQUISITION_FAILED),
                result,
            )

    def _run_selftest(
        self, request: AgentSelftestRequest, init_timeout: float
    ) -> SelftestResult:
        """Start the selftest process and read its result from the init reply."""
        self._spawn(acquisition_request=None, acquisition_paths=None, selftest=request)
        self._acquisition_uuid = None
        self._initialized = False
        self._in_flight = "selftest"
        timeout = init_timeout + request.timeout_s
        try:
            reply = self._await_reply(INIT_REQUEST_ID, timeout)
        finally:
            self._in_flight = None
        if reply is None:
            return SelftestResult(
                reason=f"no selftest result within {timeout:g} s",
                error_code=ACQUISITION_FAILED,
            )
        body = reply.get("selftest")
        if isinstance(body, dict):
            return SelftestResult.model_validate(body)
        return SelftestResult(
            reason=reply.get("error") or "selftest process gave no result",
            error_code=reply.get("error_code") or ACQUISITION_FAILED,
        )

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
                self._stuck = True
                return False

            self._stop_log_thread.set()
            for thread in (self._log_thread, self._status_thread):
                if thread:
                    thread.join(timeout=1)

            self._process = None
            self._acquisition_uuid = None
            self._initialized = False
            self._command_queue = None
            self._response_queue = None
            self._status_queue = None
            self._log_queue = None
            self._log_thread = None
            self._status_thread = None
            self._snapshot = self._snapshot_at = None
            self._stuck = False
            self._recording_since = None

            self._logger.info(
                f"Acquisition process destroyed (exit code {process.exitcode})"
            )
            return True

    # COMMANDS TO PROCESS
    def get_status(self) -> AcquisitionStatusResponse:
        """The process's latest status heartbeat; never waits on the process.

        A heartbeat older than `HEARTBEAT_STALE_S` is returned with a
        `response_error`, as is a process that has not published one yet (still
        initialising).
        """
        status = self._status()
        status.agent_state = self.state
        status.last_session = self._session
        status.last_selftest = self._selftest
        return status

    def _status(self) -> AcquisitionStatusResponse:
        if self._process is None:
            return AcquisitionStatusResponse(running=False, acquisition_uuid=None)
        if self._exit_code() is not None:
            return AcquisitionStatusResponse(
                running=False, response_error=self._died_message()
            )
        snapshot, at = self._snapshot, self._snapshot_at
        if snapshot is None or at is None:
            return AcquisitionStatusResponse(
                running=True,
                acquisition_uuid=(
                    UUID(self._acquisition_uuid) if self._acquisition_uuid else None
                ),
                instance_name=self._instance_name,
                response_error="no status from the acquisition process yet",
            )
        status = AcquisitionStatusResponse.model_validate(snapshot)
        status.heartbeat_age_s = round(time.monotonic() - at, 3)
        if status.heartbeat_age_s > HEARTBEAT_STALE_S:
            status.response_error = (
                "acquisition process alive but not responding (last status "
                f"{status.heartbeat_age_s:.1f} s ago)"
            )
        return status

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
        """UUID of the session the process was started for, None without one."""
        return self._acquisition_uuid if self._process is not None else None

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
        with self._lock:
            return self._command("start_preview", COMMAND_TIMEOUT_S)

    def start_recording(self) -> CommandReply:
        with self._lock:
            reply = self._command("start_recording", COMMAND_TIMEOUT_S)
            if reply["success"] and self._recording_since is None:
                self._recording_since = time.monotonic()
                self._start_duration_check()
            return reply

    def _start_duration_check(self) -> None:
        thread = threading.Thread(
            target=self._check_duration,
            args=(self._acquisition_uuid,),
            name="max-recording-duration",
            daemon=True,
        )
        self._duration_thread = thread
        thread.start()

    def _recording_over_limit(self, acquisition_uuid: str | None) -> bool | None:
        """Whether this recording reached its limit; None once it is no longer on."""
        if (
            acquisition_uuid is None
            or self._acquisition_uuid != acquisition_uuid
            or self._process is None
            or self._recording_since is None
            or self._max_recording_s is None
        ):
            return None
        return time.monotonic() - self._recording_since >= self._max_recording_s

    def _check_duration(self, acquisition_uuid: str | None) -> None:
        """Stop the recording at `max_recording_duration_sec`, on the agent's clock.

        The limit holds without the conductor: a recording whose host crashed or
        lost the network ends and is saved instead of filling the disk. The check
        is repeated under the transition lock, so a stop that got there first is
        not followed by a second one.
        """
        while True:
            time.sleep(DURATION_CHECK_S)
            over = self._recording_over_limit(acquisition_uuid)
            if over is None:
                return
            if not over:
                continue
            with self._lock:
                if acquisition_uuid is None or not self._recording_over_limit(
                    acquisition_uuid
                ):
                    return
                self._logger.warning(
                    f"Recording reached max_recording_duration_sec "
                    f"({self._max_recording_s:g} s): stopping it"
                )
                self._stop(acquisition_uuid, SessionResult.MAX_DURATION, "max_duration")
                return

    def stop_acquisition_reply(
        self, acquisition_uuid: str | UUID, reason: str = "stop"
    ) -> CommandReply:
        """Stop and save; `error_code` is set whenever the stop failed.

        A stop naming another session's UUID is rejected by the process with
        `error_code` `UUID_MISMATCH` ("uuid_mismatch"); the process is left running
        and recording. Any other outcome ends the process: after its reply (it saves
        and exits by itself), or when it is dead or does not reply in time.

        Idempotent per session: a stop for the UUID of the session that already
        ended (stopped at its max duration, by an earlier or concurrent stop, by a
        reset or a signal) returns the reply that ended it.

        ``reason`` is recorded in ``last_session.reason`` (``shutdown`` for the stop
        on a signal).
        """
        with self._lock:
            return self._stop(acquisition_uuid, SessionResult.STOPPED, reason)

    def _stop(
        self, acquisition_uuid: str | UUID, result: SessionResult, reason: str
    ) -> CommandReply:
        """`stop_acquisition_reply` under the transition lock; ``result`` is the
        session result when the stop succeeds."""
        if self._process is None:
            ended = self._ended_session_reply(acquisition_uuid)
            if ended is not None:
                self._logger.info(
                    f"Acquisition {acquisition_uuid} already ended "
                    f"({self._session.result if self._session else '?'})"
                )
                return ended
            return failed_reply("no acquisition process", WRONG_STATE)
        if self._exit_code() is not None:
            died = failed_reply(self._died_message(), ACQUISITION_FAILED)
            self._end_session(SessionResult.DIED, "died", died)
            self.destroy_process()
            return died

        reply = self._stop_request(str(acquisition_uuid))
        if reply is not None and reply.get("error_code") == UUID_MISMATCH:
            return failed_reply(reply.get("error"), UUID_MISMATCH)

        if reply is None:
            stopped = failed_reply(
                f"no reply to 'stop' within {STOP_TIMEOUT_S} s", ACQUISITION_FAILED
            )
        else:
            stopped = _from_process(reply)
        process = self._process
        if not self.destroy_process() and process is not None and process.is_alive():
            stopped["success"] = False
            stopped["error_code"] = ACQUISITION_FAILED
            stopped["error"] = "; ".join(
                e
                for e in (
                    stopped["error"],
                    f"acquisition process {process.pid} did not exit and is still "
                    "alive",
                )
                if e
            )
        self._end_session(
            result if stopped["success"] else SessionResult.FAILED, reason, stopped
        )
        return stopped

    def _stop_request(self, acquisition_uuid: str) -> dict[str, Any] | None:
        """Send the process its stop; ``stopping`` while it is in flight."""
        self._in_flight = "stop"
        try:
            return self._request(
                AcquisitionCommand(
                    command="stop", params={"acquisition_uuid": acquisition_uuid}
                ),
                STOP_TIMEOUT_S,
            )
        finally:
            self._in_flight = None

    def reset(self) -> CommandReply:
        """End whatever acquisition there is, whatever its UUID, and clear ``failed``.

        A live process is sent a stop with its own UUID first, so its files are
        saved; then it is destroyed. Fails only when the process is still alive
        after SIGKILL. A later stop for the reset session gets the reply of that
        stop.
        """
        with self._lock:
            if self._process is None:
                return ok_reply()
            if self._exit_code() is None and self._acquisition_uuid is not None:
                reply = self._stop_request(self._acquisition_uuid)
                stopped = (
                    _from_process(reply)
                    if reply is not None
                    else failed_reply(
                        f"no reply to 'stop' within {STOP_TIMEOUT_S} s",
                        ACQUISITION_FAILED,
                    )
                )
                self._end_session(
                    SessionResult.RESET, "reset", stopped, error="reset by request"
                )
            else:
                self._end_session(
                    SessionResult.DIED,
                    "died",
                    failed_reply(self._died_message(), ACQUISITION_FAILED),
                )
            process = self._process
            if self.destroy_process() or process is None:
                return ok_reply()
            return failed_reply(
                f"acquisition process {process.pid} is still alive after SIGKILL",
                ACQUISITION_FAILED,
            )

    def stop_acquisition(
        self, acquisition_uuid: str | UUID, reason: str = "stop"
    ) -> tuple[bool, str | None]:
        """Stop and save; reports a process that had already died instead of success.

        See `stop_acquisition_reply`, which also returns the `error_code`.
        """
        reply = self.stop_acquisition_reply(acquisition_uuid, reason)
        return bool(reply["success"]), reply.get("error")


def _from_process(reply: dict[str, Any]) -> CommandReply:
    """A process command reply as a `CommandReply`; failures default to
    `ACQUISITION_FAILED` when the process sent no code."""
    if reply.get("success"):
        return ok_reply()
    return failed_reply(
        reply.get("error"), reply.get("error_code") or ACQUISITION_FAILED
    )


# Agent state for each camera phase the process publishes (`CameraStatus`); a
# phase not listed (none yet) leaves an initialized acquisition `ready`.
_STATE_BY_PHASE: dict[str, AgentState] = {
    CameraStatus.UNINITIALIZED: AgentState.INITIALIZING,
    CameraStatus.INITIALIZED: AgentState.READY,
    CameraStatus.PREVIEWING: AgentState.PREVIEWING,
    CameraStatus.RECORDING: AgentState.RECORDING,
    CameraStatus.STOPPED: AgentState.STOPPING,
    CameraStatus.ERROR: AgentState.FAILED,
}
