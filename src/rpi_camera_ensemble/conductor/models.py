from datetime import datetime
from typing import Any

from pydantic import BaseModel

# `error_code` of setup failures, next to the codes agents give in their replies.
# The agent did not answer its status endpoint.
UNREACHABLE = "unreachable"
# The agent speaks another API schema version, or has no /agent/info at all.
INCOMPATIBLE_AGENT = "incompatible_agent"
# The agent reports another instance_name than its ensemble entry names.
WRONG_AGENT = "wrong_agent"
# The agent requires an API token the conductor does not have or got wrong.
UNAUTHORIZED = "unauthorized"
# The agent does not list the selftest in its capabilities (older release).
SELFTEST_UNSUPPORTED = "selftest_unsupported"


def agent_features(info: dict[str, Any] | None) -> list[str]:
    """``capabilities.features`` of an agent's ``/agent/info`` reply, [] if absent."""
    capabilities = (info or {}).get("capabilities")
    if not isinstance(capabilities, dict):
        return []
    features = capabilities.get("features")
    return [str(f) for f in features] if isinstance(features, list) else []


class AgentConnection(BaseModel):
    """Connection metadata for a single agent."""

    name: str
    address: str  # agent URL, e.g. "http://192.0.2.11:8876"
    # Reply of GET /agent/info, read by setup_agents
    info: dict[str, Any] | None = None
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


class AgentResult(BaseModel):
    """Outcome of one command on one agent.

    ``status_code`` is None when no HTTP reply arrived (connection error or timeout).
    ``error_code`` is the agent's ``error_code`` or one of the setup codes above.
    ``bool(result)`` is ``success``, so code that tested the old ``bool`` results
    keeps working.
    """

    agent_name: str
    success: bool
    status_code: int | None = None
    error: str | None = None
    error_code: str | None = None
    body: dict[str, Any] | None = None

    def __bool__(self) -> bool:
        return self.success


class EnsembleResult(dict[str, AgentResult]):
    """Per-agent results of one ensemble command, keyed by agent name."""

    @property
    def failed(self) -> list[str]:
        """Names of the agents on which the command failed."""
        return [name for name, result in self.items() if not result.success]

    @property
    def succeeded(self) -> list[str]:
        return [name for name, result in self.items() if result.success]

    @property
    def ok(self) -> bool:
        return not self.failed


class EnsembleError(RuntimeError):
    """A command failed on one or more agents; ``results`` has every outcome."""

    def __init__(self, operation: str, results: EnsembleResult) -> None:
        self.operation = operation
        self.results = results
        details = "; ".join(
            f"{name}: {results[name].error or 'failed'}"
            + (
                f" (HTTP {results[name].status_code})"
                if results[name].status_code is not None
                else ""
            )
            for name in results.failed
        )
        super().__init__(
            f"{operation} failed on {len(results.failed)}/{len(results)} agents "
            f"({', '.join(results.failed)}): {details}"
        )

    @property
    def failed(self) -> list[str]:
        """Names of the agents on which the command failed."""
        return self.results.failed
