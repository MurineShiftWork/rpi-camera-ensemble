from datetime import timedelta
from typing import TYPE_CHECKING
from uuid import UUID

from rpi_camera_ensemble.config.acquisition import (
    AcquisitionConfigsResponse,
    AcquisitionStatusResponse,
    AgentAcquisitionRequest,
)
from rpi_camera_ensemble.config.agent import AgentConfig
from rpi_camera_ensemble.config.api_models import (
    AcquisitionInitResponse,
    AcquisitionStartPreviewResponse,
    AcquisitionStartRecordResponse,
    AcquisitionStopResponse,
    AgentStatusResponse,
)

if TYPE_CHECKING:
    from rpi_camera_ensemble.agent.agent import Agent


class AgentAPIInterface:
    """Exposes specific Agent methods/attributes to the public API."""

    def __init__(self, agent: "Agent") -> None:
        self.agent = agent

    # AGENT
    @property
    def agent_uptime(self) -> timedelta:
        return self.agent.uptime

    @property
    def agent_status(self) -> AgentStatusResponse:
        return self.agent.status

    @property
    def agent_config(self) -> AgentConfig:
        return self.agent.config

    def agent_logs(self, limit: int | None = None) -> dict[str, str]:
        """Get the logs of the agent."""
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

        # Check disk space
        if not self.agent.has_sufficient_disk_space(
            acquisition_request=acquisition_request
        ):
            return AcquisitionInitResponse(
                success=False, error="Insufficient disk space"
            )

        # Create acquisition paths
        acquisition_paths = self.agent.create_acquisition_paths(
            acquisition_path=acquisition_request.session.acquisition_path,
            basename=acquisition_request.session.acquisition_name,
            acquisition_start_time=acquisition_request.session.acquisition_start_time,
        )

        # Create acquisition process (opens camera, ...)
        success, error = self.agent.acquisition_process_mgr.create_process(
            acquisition_request=acquisition_request, acquisition_paths=acquisition_paths
        )
        return AcquisitionInitResponse(success=success, error=error)

    def acquisition_start_preview(self) -> AcquisitionStartPreviewResponse:
        """Start preview"""
        success, error = self.agent.acquisition_process_mgr.start_preview()
        return AcquisitionStartPreviewResponse(success=success, error=error)

    def acquisition_start_record(self) -> AcquisitionStartRecordResponse:
        """Start recording"""
        success, error = self.agent.acquisition_process_mgr.start_recording()
        return AcquisitionStartRecordResponse(success=success, error=error)

    def acquisition_stop(self, acquisition_uuid: str | UUID) -> AcquisitionStopResponse:
        """Stop recording and acquisition process"""
        success, error = self.agent.acquisition_process_mgr.stop_acquisition(
            acquisition_uuid=acquisition_uuid
        )
        return AcquisitionStopResponse(success=success, error=error)
