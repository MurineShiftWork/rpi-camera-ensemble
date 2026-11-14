from datetime import datetime
from typing import Any
from uuid import UUID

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


# `error_code` values in the acquisition process's command replies, for callers that
# must tell one failure from another (e.g. to choose an HTTP status).
UUID_MISMATCH = "uuid_mismatch"
