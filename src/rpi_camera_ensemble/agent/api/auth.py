"""Bearer token check for the agent API.

The expected token sits in ``app.state.api_token`` (set by the agent from its
config). Without one every request passes, so agents deployed before a token was
configured keep working. The comparison runs in constant time.
"""

import hmac
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

# error_code of a command refused for a missing or wrong token
UNAUTHORIZED = "unauthorized"

_bearer = HTTPBearer(auto_error=False, description="Agent API token")


def require_token(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> None:
    """Refuse the request with 401 unless it carries the agent's token."""
    expected: str | None = getattr(request.app.state, "api_token", None)
    if not expected:
        return
    given = credentials.credentials if credentials is not None else ""
    if not hmac.compare_digest(given.encode(), expected.encode()):
        raise HTTPException(
            status_code=401,
            detail="missing or invalid API token",
            headers={"WWW-Authenticate": "Bearer"},
        )
