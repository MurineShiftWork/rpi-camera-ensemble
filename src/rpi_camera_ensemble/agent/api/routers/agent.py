from fastapi import APIRouter, Depends, HTTPException, Query, Request

from rpi_camera_ensemble.agent.agent_api_interface import AgentAPIInterface
from rpi_camera_ensemble.agent.api.auth import require_token
from rpi_camera_ensemble.agent.maintenance_threads import (
    DEFAULT_LOG_LINES,
    MAX_LOG_LINES,
)
from rpi_camera_ensemble.config.agent import AgentConfig
from rpi_camera_ensemble.config.api_models import (
    AgentInfoResponse,
    AgentStatusResponse,
)


def get_agent_interface(request: Request) -> AgentAPIInterface:
    return request.app.state.agent_interface


agent_router = APIRouter(prefix="/agent", tags=["agent"])


@agent_router.get("/info", response_model=AgentInfoResponse)
def get_info(
    agent: AgentAPIInterface = Depends(get_agent_interface),
):
    """Version, API schema version, instance name and capabilities of the agent."""
    return agent.agent_info


@agent_router.get("/status", response_model=AgentStatusResponse)
def get_status(
    agent: AgentAPIInterface = Depends(get_agent_interface),
):
    """Get the status of the agent."""
    return agent.agent_status


@agent_router.get(
    "/config", response_model=AgentConfig, dependencies=[Depends(require_token)]
)
def get_agent_config(
    agent: AgentAPIInterface = Depends(get_agent_interface),
):
    """Get the configuration of the agent."""
    return agent.agent_config


@agent_router.get("/logs", response_model=dict, dependencies=[Depends(require_token)])
def get_logs(
    agent: AgentAPIInterface = Depends(get_agent_interface),
    limit: int = Query(DEFAULT_LOG_LINES, ge=1, le=MAX_LOG_LINES),
):
    """The agent's last ``limit`` log lines, keyed by log file name."""
    try:
        return agent.agent_logs(limit=limit)
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))
