from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, field_validator

from rpi_camera_ensemble.config._mixin import ConfigMixin
from rpi_camera_ensemble.utils import resolve_path


class ConductorConfig(ConfigMixin, BaseModel):
    """Conductor-side orchestration settings (timeouts, heartbeat, logging, paths).

    All fields have defaults so ``ConductorConfig()`` is a valid minimal config.
    Pass ``log_dir`` and optionally ``data_dir`` to control where the conductor
    writes logs and session YAML copies.
    """

    # General
    conductor_uuid: UUID = Field(default_factory=uuid4)
    conductor_created: datetime = Field(default_factory=datetime.now)

    data_dir: Path | None = None

    # Logging
    log_dir: Path = resolve_path("~/rce_log")
    log_level: str = "INFO"
    max_log_dir_size: int = 1 * 1024**3  # 1 GB
    max_log_files: int = 1000
    log_check_interval: int = 600  # seconds

    # NOTE: This is Conductor hard limit for shutdown signal.
    #  Acquisition can only specify limits below this
    max_recording_duration_sec: float = Field(default=3600 * 3.0, ge=1, le=3600 * 24.0)

    # Heartbeat: one task per agent, started by setup_agents()
    enable_heartbeat: bool = True
    heartbeat_interval: float = Field(default=5.0, ge=0.1)  # seconds

    # HTTP timeouts (seconds) per request. Each must exceed the agent's own budget
    # for the call, or the conductor gives up while the Pi is still working and the
    # next call finds it busy. The agent waits up to 10 s for a preview/record reply.
    # A hung init takes 30 s, then the process teardown: 15 s for a clean exit plus
    # 2 s after SIGTERM and 2 s after SIGKILL (49 s). A stop takes 20 s for the reply
    # plus the same teardown (39 s).
    request_timeout: float = Field(default=15.0, gt=0)
    init_timeout: float = Field(default=60.0, gt=0)
    stop_timeout: float = Field(default=45.0, gt=0)

    @field_validator("log_dir", "data_dir", mode="before")
    @staticmethod
    def ensure_path_is_directory(v):
        if isinstance(v, str):
            return Path(v)
        return v
