from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from pydantic import BaseModel

from rpi_camera_ensemble.acquisition.process.models import (
    INVALID_REQUEST,
    WRONG_STATE,
)
from rpi_camera_ensemble.agent.agent_api_interface import (
    AcquisitionRequestError,
    AgentAPIInterface,
)
from rpi_camera_ensemble.agent.api.auth import UNAUTHORIZED, require_token
from rpi_camera_ensemble.config.acquisition import (
    AcquisitionConfigsResponse,
    AcquisitionStatusResponse,
    AgentAcquisitionRequest,
)
from rpi_camera_ensemble.config.api_models import (
    AcquisitionInitResponse,
    AcquisitionResetResponse,
    AcquisitionStartPreviewResponse,
    AcquisitionStartRecordResponse,
    AcquisitionStopResponse,
)
from rpi_camera_ensemble.config.selftest import (
    AgentSelftestRequest,
    AgentSelftestResponse,
)


def get_agent_interface(request: Request) -> AgentAPIInterface:
    return request.app.state.agent_interface


class _FailureBody(BaseModel):
    """Body of every failed acquisition command (same shape as a success)."""

    success: bool = False
    error: str | None = None
    error_code: str | None = None


# Status codes a failed command can return, for the OpenAPI schema.
_FAILURE_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {"model": _FailureBody, "description": "Missing or invalid API token"},
    409: {"model": _FailureBody, "description": "Wrong state or UUID mismatch"},
    422: {"model": _FailureBody, "description": "Invalid request or config"},
    503: {"model": _FailureBody, "description": "Camera or process failure"},
    507: {"model": _FailureBody, "description": "Not enough storage"},
}


def _failure(status_code: int, body: dict[str, Any]) -> JSONResponse:
    return JSONResponse(status_code=status_code, content=jsonable_encoder(body))


def _validation_error_text(exc: RequestValidationError) -> str:
    parts = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err.get("loc", ()) if p != "body")
        parts.append(f"{loc}: {err.get('msg')}" if loc else str(err.get("msg")))
    return "invalid request: " + "; ".join(parts)


class _AcquisitionRoute(APIRoute):
    """Answers a request that fails validation, or lacks the API token, with the
    acquisition failure body.

    The ``detail`` list FastAPI returns by default is kept next to it.
    """

    def get_route_handler(self) -> Callable:
        handler = super().get_route_handler()

        async def route_handler(request: Request) -> Response:
            try:
                return await handler(request)
            except HTTPException as exc:
                if exc.status_code != 401:
                    raise
                return JSONResponse(
                    status_code=401,
                    content={
                        "success": False,
                        "error": exc.detail,
                        "error_code": UNAUTHORIZED,
                    },
                    headers=exc.headers,
                )
            except RequestValidationError as exc:
                return _failure(
                    422,
                    {
                        "success": False,
                        "error": _validation_error_text(exc),
                        "error_code": INVALID_REQUEST,
                        "detail": exc.errors(),
                    },
                )

        return route_handler


def _run_command(command: Callable[[], Any]) -> Any:
    """Run an acquisition command; a failure becomes a non-2xx with the same body."""
    try:
        return command()
    except AcquisitionRequestError as e:
        return _failure(e.status_code, e.response.model_dump(mode="json"))
    except RuntimeError as e:
        return _failure(
            409, {"success": False, "error": str(e), "error_code": WRONG_STATE}
        )


agent_acquisition_router = APIRouter(
    prefix="/agent/acquisition", tags=["acquisition"], route_class=_AcquisitionRoute
)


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
#
# A successful command replies 200 with ``{"success": true, ...}``. A failed one replies
# with the same body (``success: false`` and ``error``) under a status that says why:
# 409 wrong state or acquisition_uuid mismatch, 422 invalid request or config,
# 503 camera/hardware failure or acquisition process not responding, 507 not enough
# storage.
@agent_acquisition_router.post(
    "/init",
    response_model=AcquisitionInitResponse,
    responses=_FAILURE_RESPONSES,
    dependencies=[Depends(require_token)],
)
def init_acquisition_process(
    acquisition_request: AgentAcquisitionRequest,
    #
    agent: AgentAPIInterface = Depends(get_agent_interface),
):
    return _run_command(
        lambda: agent.acquisition_init(acquisition_request=acquisition_request)
    )


@agent_acquisition_router.post(
    "/preview",
    response_model=AcquisitionStartPreviewResponse,
    responses=_FAILURE_RESPONSES,
    dependencies=[Depends(require_token)],
)
def start_preview(
    agent: AgentAPIInterface = Depends(get_agent_interface),
):
    return _run_command(agent.acquisition_start_preview)


@agent_acquisition_router.post(
    "/record",
    response_model=AcquisitionStartRecordResponse,
    responses=_FAILURE_RESPONSES,
    dependencies=[Depends(require_token)],
)
def start_recording(
    agent: AgentAPIInterface = Depends(get_agent_interface),
):
    return _run_command(agent.acquisition_start_record)


@agent_acquisition_router.post(
    "/stop",
    response_model=AcquisitionStopResponse,
    responses=_FAILURE_RESPONSES,
    dependencies=[Depends(require_token)],
)
def stop_acquisition(
    acquisition_uuid: str,
    agent: AgentAPIInterface = Depends(get_agent_interface),
):
    return _run_command(
        lambda: agent.acquisition_stop(acquisition_uuid=acquisition_uuid)
    )


@agent_acquisition_router.post(
    "/reset",
    response_model=AcquisitionResetResponse,
    responses=_FAILURE_RESPONSES,
    dependencies=[Depends(require_token)],
)
def reset_acquisition(
    agent: AgentAPIInterface = Depends(get_agent_interface),
):
    """Admin: end any acquisition whatever its UUID (its files are saved) and clear
    the ``failed`` state, so the agent takes a new init."""
    return _run_command(agent.acquisition_reset)


@agent_acquisition_router.post(
    "/selftest",
    response_model=AgentSelftestResponse,
    responses=_FAILURE_RESPONSES,
    dependencies=[Depends(require_token)],
)
def selftest(
    selftest_request: AgentSelftestRequest | None = None,
    agent: AgentAPIInterface = Depends(get_agent_interface),
):
    """Open the camera, check a short burst of frames, and close it.

    Writes no file, emits no TTL pulse and leaves ``last_session`` as it is; the
    result is kept as ``last_selftest`` in the acquisition status. Refused (409)
    while an acquisition process exists. A failed selftest replies 503 with its
    result. Listed as ``acquisition_selftest`` in the agent's capabilities.
    """
    return _run_command(lambda: agent.acquisition_selftest(selftest_request))
