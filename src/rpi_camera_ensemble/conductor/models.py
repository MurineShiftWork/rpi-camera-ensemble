from datetime import datetime
from typing import Any

from pydantic import BaseModel


class AgentConnection(BaseModel):
    """Connection metadata for a single agent."""

    name: str
    address: str  # agent URL, e.g. "http://10.0.0.11:8876"
    last_status: dict[str, Any] | None = None
    ok: bool = False
    last_heartbeat: datetime | None = None
    consecutive_failures: int = 0


class AgentStatusResponse(BaseModel):
    """Structured status response from an agent."""

    agent_name: str
    ok: bool
    status: dict[str, Any] | None = None
    error: str | None = None
    timestamp: datetime
