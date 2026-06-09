from typing import Any
from uuid import UUID

import aiohttp

from rpi_camera_ensemble.conductor.models import AgentConnection


class AgentClient:
    """Communication client for a single agent."""

    def __init__(
        self, connection: AgentConnection, session: aiohttp.ClientSession | None = None
    ):
        self.connection = connection
        self._session = session
        self._no_parent_session = session is None
        self.base_url = f"http://{connection.address}"

    async def __aenter__(self):
        """For standalone async use."""
        if self._no_parent_session:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=10.0)
            )
        return self

    async def __aexit__(self, *args):
        if self._no_parent_session and self._session:
            await self._session.close()

    async def close(self):
        """Clean up HTTP session."""
        if self._no_parent_session and self._session:
            await self._session.close()

    async def is_online(self) -> bool:
        """Check if agent is reachable (uses get_agent_status)."""
        try:
            await self.get_agent_status()
            return True
        except Exception:
            self.connection.ok = False
            return False

    # Agent

    async def get_agent_status(self) -> dict[str, Any]:
        """Get agent system status."""
        url = f"{self.base_url}/agent/status"
        async with self._session.get(url) as resp:
            data = await resp.json()
            self.connection.last_status = data
            self.connection.ok = True
            self.connection.consecutive_failures = 0
            return data

    async def get_agent_config(self) -> dict[str, Any]:
        """Get agent configuration."""
        url = f"{self.base_url}/agent/config"
        async with self._session.get(url) as resp:
            return await resp.json()

    async def get_agent_logs(self, lines: int = 100) -> dict[str, Any]:
        """Get recent agent logs."""
        url = f"{self.base_url}/agent/logs?lines={lines}"
        async with self._session.get(url) as resp:
            return await resp.json()

    # Acquisition

    async def get_acquisition_status(self) -> dict[str, Any]:
        """Get detailed acquisition status."""
        url = f"{self.base_url}/agent/acquisition/status"
        async with self._session.get(url) as resp:
            return await resp.json()

    async def get_acquisition_uuid(self) -> dict[str, Any]:
        """Get current acquisition UUID."""
        url = f"{self.base_url}/agent/acquisition/uuid"
        async with self._session.get(url) as resp:
            return await resp.json()

    async def get_acquisition_config(self) -> dict[str, Any]:
        """Get current acquisition configuration."""
        url = f"{self.base_url}/agent/acquisition/config"
        async with self._session.get(url) as resp:
            return await resp.json()

    async def initialize_acquisition(self, acquisition_request: dict[str, Any]) -> bool:
        """Initialize acquisition settings without starting recording."""
        url = f"{self.base_url}/agent/acquisition/init"
        async with self._session.post(url, json=acquisition_request) as resp:
            return resp.status == 200

    async def start_preview(self) -> bool:
        """Start camera preview."""
        url = f"{self.base_url}/agent/acquisition/preview"
        async with self._session.post(url) as resp:
            return resp.status == 200

    async def start_recording(self) -> bool:
        """Start video recording."""
        url = f"{self.base_url}/agent/acquisition/record"
        async with self._session.post(url) as resp:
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

        async with self._session.post(url, params=params) as resp:
            return resp.status == 200

    # async def reset(self) -> bool:
    #     """Force reset agent - stops any acquisition without UUID requirement."""
    #     url = f"{self.base_url}/agent/reset"
    #     async with self._session.post(url) as resp:
    #         return resp.status == 200
