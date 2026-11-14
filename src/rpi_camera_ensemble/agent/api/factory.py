import logging

from fastapi import APIRouter, FastAPI

from rpi_camera_ensemble import __version__
from rpi_camera_ensemble.agent.api.routers import acquisition, agent


def create_api(
    api_prefix: str = "/api/v1",
    instance_name: str = "[standalone]",
    title: str = "RPi Camera Ensemble: Agent API",
    summary: str = "API for managing RPi Camera Ensemble Agent",
    description: str = "",
    debug: bool = False,
    api_token: str | None = None,
) -> FastAPI:
    """Build the agent API; ``api_token`` (if set) is required by ``require_token``."""
    # logging
    logger_mp = logging.getLogger("python_multipart")
    logger_mp.setLevel(logging.WARNING)  # Reduce noise from python-multipart

    #
    app = FastAPI(
        title=f"{title} - {instance_name}",
        summary=summary,
        description=description,
        version=__version__,
        # root_path=api_prefix,
        # openapi_prefix=api_prefix,
        openapi_url=f"{api_prefix}/openapi.json",
        docs_url=f"{api_prefix}/docs",
        redoc_url=f"{api_prefix}/redoc",
        debug=debug,
    )
    logging.info(f"Creating RCE Agent API with prefix: {api_prefix}")
    api_router = APIRouter(prefix=api_prefix)

    agent_router = agent.agent_router
    api_router.include_router(agent_router)

    agent_acquisition_router = acquisition.agent_acquisition_router
    api_router.include_router(agent_acquisition_router)
    #
    app.include_router(api_router)
    app.state.api_token = api_token
    return app
