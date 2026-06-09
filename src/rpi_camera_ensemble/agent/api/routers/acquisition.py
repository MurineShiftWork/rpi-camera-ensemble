from fastapi import APIRouter, Depends, HTTPException, Request

from rpi_camera_ensemble.agent.agent_api_interface import AgentAPIInterface
from rpi_camera_ensemble.config.acquisition import (
    AcquisitionConfigsResponse,
    AcquisitionStatusResponse,
    AgentAcquisitionRequest,
)
from rpi_camera_ensemble.config.api_models import (
    AcquisitionInitResponse,
    AcquisitionStartPreviewResponse,
    AcquisitionStartRecordResponse,
    AcquisitionStopResponse,
)


def get_agent_interface(request: Request) -> AgentAPIInterface:
    return request.app.state.agent_interface


agent_acquisition_router = APIRouter(prefix="/agent/acquisition", tags=["acquisition"])


@agent_acquisition_router.get("/status", response_model=AcquisitionStatusResponse)
def get_status(
    agent: AgentAPIInterface = Depends(get_agent_interface),
):
    try:
        return agent.acquisition_status
    except (RuntimeError, TimeoutError) as e:
        raise HTTPException(status_code=503, detail=str(e))


@agent_acquisition_router.get("/uuid", response_model=str)
def get_acquisition_uuid(
    agent: AgentAPIInterface = Depends(get_agent_interface),
):
    try:
        return str(agent.acquisition_uuid)
    except (RuntimeError, TimeoutError) as e:
        raise HTTPException(status_code=503, detail=str(e))


@agent_acquisition_router.get("/config", response_model=AcquisitionConfigsResponse)
def get_acquisition_configs(
    agent: AgentAPIInterface = Depends(get_agent_interface),
):
    try:
        return agent.acquisition_configs
    except (RuntimeError, TimeoutError) as e:
        raise HTTPException(status_code=503, detail=str(e))


# Start / Stop acquisition process
@agent_acquisition_router.post("/init", response_model=AcquisitionInitResponse)
def init_acquisition_process(
    acquisition_request: AgentAcquisitionRequest,
    #
    agent: AgentAPIInterface = Depends(get_agent_interface),
):
    try:
        acquisition_init_response = agent.acquisition_init(
            acquisition_request=acquisition_request
        )
        # if not acquisition_init_response.success:
        #     raise HTTPException(status_code=503, detail="Failed to initialize acquisition")
        return acquisition_init_response
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))


@agent_acquisition_router.post(
    "/preview", response_model=AcquisitionStartPreviewResponse
)
def start_preview(
    agent: AgentAPIInterface = Depends(get_agent_interface),
):
    try:
        agent.acquisition_start_preview()
        return AcquisitionStartPreviewResponse(success=True)
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))


@agent_acquisition_router.post("/record", response_model=AcquisitionStartRecordResponse)
def start_recording(
    agent: AgentAPIInterface = Depends(get_agent_interface),
):
    try:
        agent.acquisition_start_record()
        return AcquisitionStartRecordResponse(success=True)
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))


@agent_acquisition_router.post("/stop", response_model=AcquisitionStopResponse)
def stop_acquisition(
    acquisition_uuid: str,
    agent: AgentAPIInterface = Depends(get_agent_interface),
):
    try:
        success = agent.acquisition_stop(acquisition_uuid=acquisition_uuid)
        return AcquisitionStopResponse(success=success)
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))


# @agent_acquisition_router.post("/reset")  # TODO
# async def reset_agent():
#     """Force stop any running acquisition and reset to clean state."""
#     try:
#         # Stop recording/preview without UUID check
#         await acquisition_manager.force_stop()
#         # Clear any cached state
#         acquisition_manager.clear_state()
#         return {"status": "reset_complete"}
#     except Exception as e:
#         raise HTTPException(status_code=500, detail=str(e))
