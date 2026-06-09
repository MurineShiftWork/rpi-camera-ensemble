import threading

import uvicorn
from fastapi import FastAPI

from rpi_camera_ensemble import API_PREFIX
from rpi_camera_ensemble.agent.api.factory import create_api


class AgentAPIThread(threading.Thread):
    def __init__(
        self,
        instance_name: str,
        host: str = "",
        port: int = 8000,
        log_level: str = "info",
        api_prefix=API_PREFIX,
        debug: bool = False,
        state: dict | None = None,
    ):
        super().__init__(daemon=True)
        self.instance_name = instance_name
        self.host = host
        self.port = port
        self.log_level = log_level
        self.api_prefix = api_prefix
        self.debug = debug
        self.state = state or {}

        self.api = self._create_api()

    def _create_api(self) -> FastAPI:
        api = create_api(
            instance_name=self.instance_name,
            api_prefix=self.api_prefix,
            debug=self.debug,
        )
        for key, value in self.state.items():
            setattr(api.state, key, value)
        return api

    def run(self):
        uvicorn.run(
            self.api,
            host=self.host,
            port=self.port,
            log_level=self.log_level.lower(),
        )
