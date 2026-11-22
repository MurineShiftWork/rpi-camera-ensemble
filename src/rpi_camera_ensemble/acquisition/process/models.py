from datetime import datetime
from typing import Any, TypedDict
from uuid import UUID, uuid4

from pydantic import BaseModel, Field


class AcquisitionLog(BaseModel):
    timestamp: str
    level: str
    source: str
    message: str
    process_id: int | str
    session_uuid: str | UUID | None = None
    extra: dict[str, Any] | None = None


class AcquisitionCommand(BaseModel):
    command: str
    params: dict[str, Any] = Field(default_factory=dict)
    timestamp: datetime = Field(default_factory=datetime.now)
    # Echoed in the reply, so the manager can drop a late reply to an earlier command
    # that timed out instead of taking it as the answer to this one.
    request_id: str = Field(default_factory=lambda: uuid4().hex)


# `request_id` of the reply to the process's own initialisation.
INIT_REQUEST_ID = "init"


# `error_code` values of failed command replies, from the acquisition process and
# the process manager. Callers choose their reaction (e.g. the HTTP status) from the
# code, never from the error text.
# The stop names another session's UUID; the acquisition keeps running.
UUID_MISMATCH = "uuid_mismatch"
# The command does not fit the current state (no process, one exists already, not
# initialized).
WRONG_STATE = "wrong_state"
# The request itself is invalid (e.g. a stop without its acquisition UUID).
INVALID_REQUEST = "invalid_request"
# The camera, hardware or acquisition process failed, died or did not reply.
ACQUISITION_FAILED = "acquisition_failed"
# Not enough free storage for the requested recording.
INSUFFICIENT_STORAGE = "insufficient_storage"
# The recording stopped with its files saved, but the camera delivered no frame.
NO_FRAMES = "no_frames"


class CommandReply(TypedDict):
    """Outcome of a manager command; `error_code` is set on every failure."""

    success: bool
    error: str | None
    error_code: str | None


def ok_reply() -> CommandReply:
    return {"success": True, "error": None, "error_code": None}


def failed_reply(error: str | None, error_code: str) -> CommandReply:
    return {"success": False, "error": error, "error_code": error_code}
