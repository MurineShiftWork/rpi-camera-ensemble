from pathlib import Path

from pydantic import BaseModel, Field, field_validator

from rpi_camera_ensemble.config._mixin import ConfigMixin


class AgentConfig(ConfigMixin, BaseModel):
    """Agent server configuration."""

    instance_name: str

    # Debug and logging
    debug: bool = False
    log_level: str = "DEBUG"
    max_log_dir_size: int = 1 * 1024**3  # 1 GB
    max_log_files: int = 1000
    log_check_interval: int = 600  # seconds

    # API server
    api_host: str = "0.0.0.0"
    api_port: int = Field(default=8876, ge=1024, le=65535)

    # Directories
    log_dir: Path = Path()  # Path("/home/pi/log")
    data_dir: Path = Path()  # Path("/home/pi/data")

    @field_validator("log_dir", "data_dir", mode="before")
    @staticmethod
    def ensure_path_is_directory(v):
        if isinstance(v, str):
            return Path(v)
        return v
