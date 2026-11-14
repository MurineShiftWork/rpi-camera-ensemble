from pathlib import Path

from pydantic import Field, field_validator

from rpi_camera_ensemble.config._mixin import ConfigMixin, StrictModel


class AgentConfig(ConfigMixin, StrictModel):
    """Configuration for the per-RPi agent process (API host, directories, logging).

    Load from YAML with ``AgentConfig.from_yaml(path)`` or generate a template
    with ``rce-agent config --to-template agent.yaml``.
    The ``instance_name`` field must be unique across the ensemble (e.g. ``"rpi-01"``).
    """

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
