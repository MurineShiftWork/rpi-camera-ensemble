import subprocess
from datetime import timedelta
from typing import TYPE_CHECKING, TypeVar, cast
from uuid import UUID

from rpi_camera_ensemble.acquisition.process.models import (
    ACQUISITION_FAILED,
    INSUFFICIENT_STORAGE,
    INVALID_REQUEST,
    NO_FRAMES,
    UUID_MISMATCH,
    WRONG_STATE,
    CommandReply,
    failed_reply,
)
from rpi_camera_ensemble.config.acquisition import (
    AcquisitionConfigsResponse,
    AcquisitionStatusResponse,
    AgentAcquisitionRequest,
)
from rpi_camera_ensemble.config.agent import AgentConfig
from rpi_camera_ensemble.config.api_models import (
    AcquisitionInitResponse,
    AcquisitionResetResponse,
    AcquisitionStartPreviewResponse,
    AcquisitionStartRecordResponse,
    AcquisitionStopResponse,
    AgentInfoResponse,
    AgentStatusResponse,
)
from rpi_camera_ensemble.config.selftest import (
    AgentSelftestRequest,
    AgentSelftestResponse,
)

if TYPE_CHECKING:
    from rpi_camera_ensemble.agent.agent import Agent

AcquisitionResponse = (
    AcquisitionInitResponse
    | AcquisitionStartPreviewResponse
    | AcquisitionStartRecordResponse
    | AcquisitionStopResponse
    | AcquisitionResetResponse
    | AgentSelftestResponse
)

# HTTP status for each `error_code` of a failed command. 409: the request does not
# fit the current state or names another session; 422: invalid request; 503: camera,
# hardware or acquisition process failure; 507: not enough storage.
_STATUS_BY_ERROR_CODE = {
    UUID_MISMATCH: 409,
    WRONG_STATE: 409,
    INVALID_REQUEST: 422,
    ACQUISITION_FAILED: 503,
    NO_FRAMES: 503,
    INSUFFICIENT_STORAGE: 507,
}


R = TypeVar("R", bound=AcquisitionResponse)


class AcquisitionRequestError(Exception):
    """An acquisition command failed; carries the reply body and its HTTP status.

    The status comes from the failure's `error_code`, see `failure_status_code`.
    """

    def __init__(self, status_code: int, response: AcquisitionResponse) -> None:
        super().__init__(response.error)
        self.status_code = status_code
        self.response = response


def failure_status_code(error_code: str | None) -> int:
    """HTTP status for a failed command's `error_code`; unknown or missing is 503."""
    return _STATUS_BY_ERROR_CODE.get(error_code or "", 503)


def _checked(response_type: type[R], reply: CommandReply) -> R:
    """The response for a successful reply; raise ``AcquisitionRequestError`` else."""
    response = cast(
        R,
        response_type(
            success=reply["success"],
            error=reply["error"],
            error_code=None if reply["success"] else reply["error_code"],
        ),
    )
    if reply["success"]:
        return response
    raise AcquisitionRequestError(failure_status_code(reply["error_code"]), response)


class AgentAPIInterface:
    """Exposes specific Agent methods/attributes to the public API."""

    def __init__(self, agent: "Agent") -> None:
        self.agent = agent

    # AGENT
    @property
    def agent_uptime(self) -> timedelta:
        return self.agent.uptime

    @property
    def agent_info(self) -> AgentInfoResponse:
        return self.agent.info

    @property
    def agent_status(self) -> AgentStatusResponse:
        return self.agent.status

    @property
    def agent_config(self) -> AgentConfig:
        return self.agent.config

    def agent_logs(self, limit: int) -> dict[str, str]:
        """The agent's last ``limit`` log lines, keyed by log file name."""
        return self.agent.load_logs(limit=limit)

    # ACQUISITION (via process manager)
    @property
    def acquisition_uuid(self) -> UUID | str | None:
        """Get the UUID for the current acquisition"""
        return self.agent.acquisition_process_mgr.get_acquisition_uuid()

    @property
    def acquisition_status(
        self,
    ) -> AcquisitionStatusResponse:
        """Get the status of the acquisition (if running)"""
        return self.agent.acquisition_process_mgr.get_status()

    @property
    def acquisition_configs(self) -> AcquisitionConfigsResponse:
        """Get the acquisition configs of the current acquisition"""
        return self.agent.acquisition_process_mgr.get_config()

    # Methods
    def acquisition_init(
        self,
        acquisition_request: AgentAcquisitionRequest,
    ) -> AcquisitionInitResponse:
        """Creates acquisition process that starts camera.

        A repeated init for the live acquisition's session UUID succeeds without
        touching it; see `AcquisitionProcessManager.create_process`.
        """
        mgr = self.agent.acquisition_process_mgr
        if mgr.is_live_acquisition(acquisition_request.session.acquisition_uuid):
            return AcquisitionInitResponse(success=True, error=None)

        # The request model refuses absolute paths and '..'; this also catches a
        # symlink inside data_dir that points out of it
        try:
            self.agent.acquisition_dir(acquisition_request.session.acquisition_path)
        except ValueError as e:
            return _checked(
                AcquisitionInitResponse, failed_reply(str(e), INVALID_REQUEST)
            )

        # Fill in the camera config fields left to the agent (GPIO chip, pins, ...)
        try:
            acquisition_request = self.agent.with_hardware(acquisition_request)
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as e:
            return _checked(
                AcquisitionInitResponse, failed_reply(str(e), ACQUISITION_FAILED)
            )

        # Check disk space
        if not self.agent.has_sufficient_disk_space(
            acquisition_request=acquisition_request
        ):
            return _checked(
                AcquisitionInitResponse,
                failed_reply("Insufficient disk space", INSUFFICIENT_STORAGE),
            )

        # Create acquisition paths
        acquisition_paths = self.agent.create_acquisition_paths(
            acquisition_path=acquisition_request.session.acquisition_path,
            basename=acquisition_request.session.acquisition_name,
            acquisition_start_time=acquisition_request.session.acquisition_start_time,
        )

        # Create acquisition process (opens camera, ...)
        reply = mgr.create_process(
            acquisition_request=acquisition_request, acquisition_paths=acquisition_paths
        )
        return _checked(AcquisitionInitResponse, reply)

    def acquisition_start_preview(self) -> AcquisitionStartPreviewResponse:
        """Start preview"""
        reply = self.agent.acquisition_process_mgr.start_preview()
        return _checked(AcquisitionStartPreviewResponse, reply)

    def acquisition_start_record(self) -> AcquisitionStartRecordResponse:
        """Start recording"""
        reply = self.agent.acquisition_process_mgr.start_recording()
        return _checked(AcquisitionStartRecordResponse, reply)

    def acquisition_reset(self) -> AcquisitionResetResponse:
        """End any acquisition whatever its UUID, saving its files, and clear failed."""
        reply = self.agent.acquisition_process_mgr.reset()
        return _checked(AcquisitionResetResponse, reply)

    def acquisition_selftest(
        self, request: AgentSelftestRequest | None = None
    ) -> AgentSelftestResponse:
        """Open the camera, check a short burst of frames and close it.

        Writes no file and leaves TTL out off; the result is kept as
        ``last_selftest`` and ``last_session`` is unchanged. Refused (409) while an
        acquisition process exists; a failed selftest replies with its result and
        the status of its ``error_code``.
        """
        reply, result = self.agent.acquisition_process_mgr.selftest(
            request or AgentSelftestRequest()
        )
        response = AgentSelftestResponse(
            success=reply["success"],
            error=reply["error"],
            error_code=reply["error_code"],
            selftest=result,
        )
        if reply["success"]:
            return response
        raise AcquisitionRequestError(
            failure_status_code(reply["error_code"]), response
        )

    def acquisition_stop(self, acquisition_uuid: str | UUID) -> AcquisitionStopResponse:
        """Stop recording and acquisition process.

        The UUID is checked against the running acquisition before the stop is sent,
        so a stale or wrong UUID is refused (409) and leaves the acquisition running.
        """
        try:
            requested = UUID(str(acquisition_uuid))
        except ValueError:
            return _checked(
                AcquisitionStopResponse,
                failed_reply(
                    f"invalid acquisition_uuid {str(acquisition_uuid)!r}",
                    INVALID_REQUEST,
                ),
            )
        mgr = self.agent.acquisition_process_mgr
        current = mgr.get_acquisition_uuid()
        if current is not None and str(current) != str(requested):
            return _checked(
                AcquisitionStopResponse,
                failed_reply(
                    f"acquisition_uuid mismatch: running {current}, "
                    f"stop requested for {requested}",
                    UUID_MISMATCH,
                ),
            )
        reply = mgr.stop_acquisition_reply(acquisition_uuid=requested)
        return _checked(AcquisitionStopResponse, reply)
