import re
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

import aiohttp

from rpi_camera_ensemble import API_PREFIX
from rpi_camera_ensemble.conductor.models import AgentConnection, AgentResult


def agent_base_url(address: str) -> str:
    """Base URL of an agent's API, ending in ``API_PREFIX`` (``/api/v1``).

    Accepts ``http(s)://host:port`` or ``host:port``, with or without the API prefix
    (also the ``host:port//api/v1`` form older ensemble configs use). The scheme
    defaults to http.
    """
    if "://" not in address:
        address = f"http://{address}"
    parts = urlsplit(address)
    path = re.sub("/+", "/", parts.path).rstrip("/")
    if path.endswith(API_PREFIX):
        path = path[: -len(API_PREFIX)]
    return urlunsplit((parts.scheme, parts.netloc, path + API_PREFIX, "", ""))


class AgentClient:
    """Communication client for a single agent.

    ``connection.address`` is the agent's URL as in the ensemble config; the client
    adds the ``/api/v1`` prefix itself. ``token`` is sent as a bearer token.
    Timeouts are per request: ``init_timeout`` and ``stop_timeout`` for those
    commands, ``request_timeout`` for everything else.
    """

    def __init__(
        self,
        connection: AgentConnection,
        session: aiohttp.ClientSession | None = None,
        request_timeout: float = 15.0,
        init_timeout: float = 60.0,
        stop_timeout: float = 45.0,
        token: str | None = None,
    ):
        self.connection = connection
        # Sent on every request; agents without a token ignore it
        self._headers = {"Authorization": f"Bearer {token}"} if token else {}
        self._session = session
        self._no_parent_session = session is None
        self.base_url = agent_base_url(connection.address)
        self._request_timeout = aiohttp.ClientTimeout(total=request_timeout)
        self._init_timeout = aiohttp.ClientTimeout(total=init_timeout)
        self._stop_timeout = aiohttp.ClientTimeout(total=stop_timeout)

    async def __aenter__(self):
        """For standalone async use."""
        if self._no_parent_session:
            self._session = aiohttp.ClientSession(timeout=self._request_timeout)
        return self

    async def __aexit__(self, *args):
        if self._no_parent_session and self._session:
            await self._session.close()

    async def close(self):
        """Clean up HTTP session."""
        if self._no_parent_session and self._session:
            await self._session.close()

    async def is_online(self) -> bool:
        """True if the agent answers its status endpoint with a 2xx status."""
        try:
            await self.get_agent_status()
            return True
        except Exception:
            self.connection.ok = False
            self.connection.consecutive_failures += 1
            return False

    # Agent

    async def get_agent_status(self) -> dict[str, Any]:
        """Get agent system status; raises ``ClientResponseError`` on non-2xx."""
        url = f"{self.base_url}/agent/status"
        async with self._session.get(
            url, headers=self._headers, timeout=self._request_timeout
        ) as resp:
            resp.raise_for_status()
            data = await resp.json()
            self.connection.last_status = data
            self.connection.ok = True
            self.connection.last_heartbeat = datetime.now()
            self.connection.consecutive_failures = 0
            return data

    async def get_agent_info(self) -> dict[str, Any]:
        """Get the agent's version, API schema version and instance name.

        Raises ``ClientResponseError`` on non-2xx (404 on agents without the
        endpoint).
        """
        url = f"{self.base_url}/agent/info"
        async with self._session.get(
            url, headers=self._headers, timeout=self._request_timeout
        ) as resp:
            resp.raise_for_status()
            data = await resp.json()
            self.connection.info = data
            return data

    async def get_agent_config(self) -> dict[str, Any]:
        """Get agent configuration; raises ``ClientResponseError`` on non-2xx (401
        if the agent requires another token)."""
        url = f"{self.base_url}/agent/config"
        async with self._session.get(
            url, headers=self._headers, timeout=self._request_timeout
        ) as resp:
            resp.raise_for_status()
            return await resp.json()

    async def get_agent_logs(self, limit: int = 100) -> dict[str, Any]:
        """Get the agent's last ``limit`` log lines."""
        url = f"{self.base_url}/agent/logs"
        async with self._session.get(
            url,
            headers=self._headers,
            params={"limit": str(limit)},
            timeout=self._request_timeout,
        ) as resp:
            return await resp.json()

    # Acquisition

    async def get_acquisition_status(self) -> dict[str, Any]:
        """Get detailed acquisition status."""
        url = f"{self.base_url}/agent/acquisition/status"
        async with self._session.get(
            url, headers=self._headers, timeout=self._request_timeout
        ) as resp:
            return await resp.json()

    async def get_acquisition_uuid(self) -> dict[str, Any]:
        """Get current acquisition UUID."""
        url = f"{self.base_url}/agent/acquisition/uuid"
        async with self._session.get(
            url, headers=self._headers, timeout=self._request_timeout
        ) as resp:
            return await resp.json()

    async def get_acquisition_config(self) -> dict[str, Any]:
        """Get current acquisition configuration."""
        url = f"{self.base_url}/agent/acquisition/config"
        async with self._session.get(
            url, headers=self._headers, timeout=self._request_timeout
        ) as resp:
            return await resp.json()

    async def _command(
        self,
        url: str,
        timeout: aiohttp.ClientTimeout,
        json: Any = None,
        params: dict[str, str] | None = None,
    ) -> AgentResult:
        """POST an acquisition command and read the agent's reply.

        Success needs a 2xx status and ``success: true`` in the body: agents before
        the status codes were introduced answer failures with 200 and
        ``success: false``.
        """
        name = self.connection.name
        try:
            async with self._session.post(
                url, headers=self._headers, json=json, params=params, timeout=timeout
            ) as resp:
                status = resp.status
                try:
                    body = await resp.json(content_type=None)
                except (aiohttp.ContentTypeError, ValueError):
                    body = None
        except (TimeoutError, aiohttp.ClientError) as e:
            return AgentResult(
                agent_name=name, success=False, error=f"{type(e).__name__}: {e}"
            )

        if not isinstance(body, dict):
            body = None
        reply = body or {}
        success = 200 <= status < 300 and reply.get("success") is True
        error = reply.get("error") or reply.get("detail")
        if not success and not error:
            error = f"HTTP {status}"
        error_code = reply.get("error_code")
        return AgentResult(
            agent_name=name,
            success=success,
            status_code=status,
            error=None if error is None else str(error),
            error_code=None if success or error_code is None else str(error_code),
            body=body,
        )

    async def initialize_acquisition(
        self, acquisition_request: dict[str, Any]
    ) -> AgentResult:
        """Initialize acquisition settings without starting recording."""
        url = f"{self.base_url}/agent/acquisition/init"
        return await self._command(url, self._init_timeout, json=acquisition_request)

    async def start_preview(self) -> AgentResult:
        """Start camera preview."""
        return await self._command(
            f"{self.base_url}/agent/acquisition/preview", self._request_timeout
        )

    async def start_recording(self) -> AgentResult:
        """Start video recording."""
        return await self._command(
            f"{self.base_url}/agent/acquisition/record", self._request_timeout
        )

    async def reset(self) -> AgentResult:
        """End any acquisition on the agent whatever its UUID, and clear failed."""
        return await self._command(
            f"{self.base_url}/agent/acquisition/reset", self._stop_timeout
        )

    async def selftest(
        self, selftest_request: dict[str, Any], timeout: float
    ) -> AgentResult:
        """Run the agent's camera selftest; ``body["selftest"]`` holds its result.

        ``timeout`` covers the camera open, the burst and the release; the agent
        refuses (409) while it holds an acquisition.
        """
        return await self._command(
            f"{self.base_url}/agent/acquisition/selftest",
            aiohttp.ClientTimeout(total=timeout),
            json=selftest_request,
        )

    async def stop(self, acquisition_uuid: UUID | str | None = None) -> AgentResult:
        """Stop recording and preview and end the acquisition process.

        The agent refuses (409) a UUID that is not the running acquisition's.
        """
        params = {}
        if acquisition_uuid:
            params["acquisition_uuid"] = str(acquisition_uuid)
        return await self._command(
            f"{self.base_url}/agent/acquisition/stop", self._stop_timeout, params=params
        )

    # async def reset(self) -> bool:
    #     """Force reset agent - stops any acquisition without UUID requirement."""
    #     url = f"{self.base_url}/agent/reset"
    #     async with self._session.post(url) as resp:
    #         return resp.status == 200
