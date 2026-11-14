import re
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

import aiohttp

from rpi_camera_ensemble import API_PREFIX
from rpi_camera_ensemble.conductor.models import AgentConnection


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
    adds the ``/api/v1`` prefix itself. Timeouts are per request: ``init_timeout``
    and ``stop_timeout`` for those commands, ``request_timeout`` for everything else.
    """

    def __init__(
        self,
        connection: AgentConnection,
        session: aiohttp.ClientSession | None = None,
        request_timeout: float = 15.0,
        init_timeout: float = 60.0,
        stop_timeout: float = 45.0,
    ):
        self.connection = connection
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
        async with self._session.get(url, timeout=self._request_timeout) as resp:
            resp.raise_for_status()
            data = await resp.json()
            self.connection.last_status = data
            self.connection.ok = True
            self.connection.last_heartbeat = datetime.now()
            self.connection.consecutive_failures = 0
            return data

    async def get_agent_config(self) -> dict[str, Any]:
        """Get agent configuration."""
        url = f"{self.base_url}/agent/config"
        async with self._session.get(url, timeout=self._request_timeout) as resp:
            return await resp.json()

    async def get_agent_logs(self, limit: int = 100) -> dict[str, Any]:
        """Get the agent's last ``limit`` log lines."""
        url = f"{self.base_url}/agent/logs"
        async with self._session.get(
            url, params={"limit": str(limit)}, timeout=self._request_timeout
        ) as resp:
            return await resp.json()

    # Acquisition

    async def get_acquisition_status(self) -> dict[str, Any]:
        """Get detailed acquisition status."""
        url = f"{self.base_url}/agent/acquisition/status"
        async with self._session.get(url, timeout=self._request_timeout) as resp:
            return await resp.json()

    async def get_acquisition_uuid(self) -> dict[str, Any]:
        """Get current acquisition UUID."""
        url = f"{self.base_url}/agent/acquisition/uuid"
        async with self._session.get(url, timeout=self._request_timeout) as resp:
            return await resp.json()

    async def get_acquisition_config(self) -> dict[str, Any]:
        """Get current acquisition configuration."""
        url = f"{self.base_url}/agent/acquisition/config"
        async with self._session.get(url, timeout=self._request_timeout) as resp:
            return await resp.json()

    async def initialize_acquisition(self, acquisition_request: dict[str, Any]) -> bool:
        """Initialize acquisition settings without starting recording."""
        url = f"{self.base_url}/agent/acquisition/init"
        async with self._session.post(
            url, json=acquisition_request, timeout=self._init_timeout
        ) as resp:
            return resp.status == 200

    async def start_preview(self) -> bool:
        """Start camera preview."""
        url = f"{self.base_url}/agent/acquisition/preview"
        async with self._session.post(url, timeout=self._request_timeout) as resp:
            return resp.status == 200

    async def start_recording(self) -> bool:
        """Start video recording."""
        url = f"{self.base_url}/agent/acquisition/record"
        async with self._session.post(url, timeout=self._request_timeout) as resp:
            return resp.status == 200

    # async def stop(self) -> bool:  # FIXME: missing acquisition_uuid ?
    #     """Unified stop - stops recording, preview, and cleans up acquisition."""
    #     url = f"{self.base_url}/agent/acquisition/stop"
    #     async with self._session.post(url) as resp:
    #         return resp.status == 200
    async def stop(self, acquisition_uuid: UUID | str | None = None) -> bool:
        """Unified stop - stops recording, preview, and cleans up acquisition."""
        url = f"{self.base_url}/agent/acquisition/stop"

        # Add acquisition_uuid as query param or in body if needed
        params = {}
        if acquisition_uuid:
            params["acquisition_uuid"] = str(acquisition_uuid)

        async with self._session.post(
            url, params=params, timeout=self._stop_timeout
        ) as resp:
            return resp.status == 200

    # async def reset(self) -> bool:
    #     """Force reset agent - stops any acquisition without UUID requirement."""
    #     url = f"{self.base_url}/agent/reset"
    #     async with self._session.post(url) as resp:
    #         return resp.status == 200
