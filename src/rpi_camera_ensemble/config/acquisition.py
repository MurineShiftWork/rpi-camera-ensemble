import logging
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from typing import Any, Self, cast
from uuid import UUID, uuid4

import yaml
from pydantic import (
    BaseModel,
    Field,
    SecretStr,
    field_serializer,
    field_validator,
    model_validator,
)

from rpi_camera_ensemble import naming
from rpi_camera_ensemble.config._mixin import ConfigMixin, StrictModel
from rpi_camera_ensemble.config.camera.camera import CameraConfig
from rpi_camera_ensemble.config.selftest import SelftestResult
from rpi_camera_ensemble.utils import datetime_now_str, resolve_path

# Paths


@dataclass
class AcquisitionPaths:
    """Paths of the files one agent writes for one acquisition.

    Path pattern (see ``rpi_camera_ensemble.naming``):
        data_root /
            acquisition_path /
                {basename}.rce.{instance}.{timestamp}.{filetype}
    """

    data_root: str | Path
    acquisition_path: str | Path  # can be nested
    basename: str
    instance_name: str
    timestamp: str = field(default_factory=datetime_now_str)

    @property
    def base_dir(self) -> Path:
        return resolve_path(self.data_root) / self.acquisition_path

    def _path(self, filetype: str) -> Path:
        return self.base_dir / naming.file_name(
            self.basename, self.instance_name, self.timestamp, filetype
        )

    @property
    def video(self) -> Path:
        return self._path(naming.VIDEO)

    @property
    def metadata(self) -> Path:
        return self._path(naming.METADATA)

    @property
    def ttl_in(self) -> Path:
        return self._path(naming.TTL_IN)

    @property
    def ttl_out(self) -> Path:
        return self._path(naming.TTL_OUT)

    @property
    def ttl_in_partial(self) -> Path:
        return self._path(naming.TTL_IN_PARTIAL)

    @property
    def ttl_out_partial(self) -> Path:
        return self._path(naming.TTL_OUT_PARTIAL)

    @property
    def debug_acq_meta(self) -> Path:
        return self._path(naming.DEBUG_ACQ_META)

    @property
    def debug_ttl_emitter(self) -> Path:
        return self._path(naming.DEBUG_TTL_TX)

    def ensure_dirs(self) -> None:
        self.base_dir.mkdir(parents=True, exist_ok=True)
        logging.info(f"Acquisition dir created: {self.base_dir.as_posix()}")


def posix_acquisition_path(acquisition_path: str | PurePath) -> str:
    """``acquisition_path`` with ``/`` separators, as the agents take it.

    A path object gives its POSIX form; a string with ``\\`` is read as a Windows
    path. The conductor converts here, so a conductor on Windows (or a caller
    passing a Windows path) works with agents on Linux, which refuse a ``\\``.
    """
    if isinstance(acquisition_path, PurePath):
        return acquisition_path.as_posix()
    text = str(acquisition_path)
    return PureWindowsPath(text).as_posix() if "\\" in text else text


def check_acquisition_location(
    acquisition_path: str | Path, acquisition_name: str
) -> None:
    """Raise ``ValueError`` unless the pair names a place inside a data directory.

    ``acquisition_path`` is joined onto the agent's ``data_dir`` (and the
    conductor's), so it must be relative and free of ``..``; ``acquisition_name``
    starts every file name, so it must not contain a path separator. The path is
    read both as POSIX and as Windows, so a drive (``C:``), a ``\\`` root or a
    backslash is refused on any OS: the conductor may run on Windows and the
    agent on Linux, or the other way round. The agent also checks the resolved
    directory, which catches symlinks.
    """
    text = (
        acquisition_path.as_posix()
        if isinstance(acquisition_path, PurePath)
        else str(acquisition_path)
    )
    posix = PurePosixPath(text)
    windows = PureWindowsPath(text)
    if posix.is_absolute() or text.startswith("~") or windows.drive or windows.root:
        raise ValueError(
            f"acquisition_path {text!r} must be relative to the data directory"
        )
    if ".." in posix.parts or ".." in windows.parts:
        raise ValueError(f"acquisition_path {text!r} must not contain '..'")
    if "\\" in text:
        raise ValueError(f"acquisition_path {text!r} must use '/' as separator")
    if (
        not acquisition_name
        or acquisition_name in {".", ".."}
        or any(c in acquisition_name for c in "/\\\0")
    ):
        raise ValueError(
            f"acquisition_name {acquisition_name!r} must be a file name part, "
            "without path separators"
        )


# Acquisition

# Format version of the ensemble YAML. A file without ``schema_version`` is version 1;
# a file from a newer release is refused rather than read with keys dropped.
ENSEMBLE_SCHEMA_VERSION = 1


class AcquisitionSession(ConfigMixin, StrictModel):
    """Runtime session metadata (auto-generated)."""

    acquisition_path: Path
    acquisition_name: str
    acquisition_uuid: UUID = Field(default_factory=uuid4)
    acquisition_start_time: datetime = Field(default_factory=datetime.now)

    @model_validator(mode="before")
    def _cast_acquisition_path(cls, values: dict) -> dict:
        path = values.get("acquisition_path")
        if isinstance(path, str):
            values["acquisition_path"] = Path(path)
        return values

    @field_serializer("acquisition_path")
    def _acquisition_path_posix(self, path: PurePath) -> str:
        # str() of a WindowsPath has backslashes, which the agents refuse
        return path.as_posix()


class AcquisitionSettings(ConfigMixin, StrictModel):
    """Shared acquisition settings applied to every agent in the ensemble."""

    max_recording_duration_sec: float = Field(default=3600 * 3.0, ge=1, le=3600 * 24.0)


class AgentAcquisitionConfig(ConfigMixin, StrictModel):
    """Per-agent endpoint URL and camera configuration stored in the ensemble YAML.

    ``instance_name``, when set, is the name in the agent's own config; the
    conductor refuses an agent at ``api_url`` that reports another one.
    """

    api_url: str  # e.g. "http://192.0.2.111:8876/{API_PREFIX}"
    instance_name: str | None = None
    camera_config: CameraConfig


class EnsembleAcquisitionConfig(ConfigMixin, StrictModel):
    """Top-level ensemble config: shared settings plus per-agent acquisition configs.

    Load from YAML with ``EnsembleAcquisitionConfig.from_yaml(path)``.
    Call ``initialize_session()`` before ``Conductor.initialize_acquisition()`` to
    attach a unique session UUID and start time.
    """

    schema_version: int = Field(default=ENSEMBLE_SCHEMA_VERSION, ge=1)
    # Bearer token for the agents; unset falls back to $RCE_API_TOKEN. Never
    # written back to a file (session copies, templates).
    api_token: SecretStr | None = Field(default=None, exclude=True)
    settings: AcquisitionSettings = Field(default_factory=AcquisitionSettings)
    agents: dict[str, AgentAcquisitionConfig]  # {instance_name: config}

    # Runtime only (excluded from template YAML)
    session: AcquisitionSession | None = Field(default=None)

    @field_validator("schema_version")
    @classmethod
    def _supported_schema_version(cls, v: int) -> int:
        if v > ENSEMBLE_SCHEMA_VERSION:
            raise ValueError(
                f"ensemble config schema_version {v} is newer than this "
                f"rpi-camera-ensemble supports ({ENSEMBLE_SCHEMA_VERSION}); "
                "update rpi-camera-ensemble"
            )
        return v

    @model_validator(mode="after")
    def validate_agents(self) -> Self:
        if not self.agents:
            raise ValueError("At least one agent must be configured")
        return self

    def initialize_session(
        self, acquisition_path: str | Path, acquisition_name: str
    ) -> None:
        """Attach a new ``AcquisitionSession`` (UUID + start time) to this config.

        Must be called before ``Conductor.initialize_acquisition()`` if the session
        was not already set. Raises ``ValueError`` for a path or name that would
        leave the data directory (see ``check_acquisition_location``).
        """
        acquisition_path = posix_acquisition_path(acquisition_path)
        check_acquisition_location(acquisition_path, acquisition_name)
        self.session = AcquisitionSession(
            acquisition_path=Path(acquisition_path),
            acquisition_name=acquisition_name,
        )

    def get_agent_request(self, instance_name: str) -> "AgentAcquisitionRequest":
        """Build the ``AgentAcquisitionRequest`` payload to POST to a named agent."""
        if instance_name not in self.agents:
            raise KeyError(f"Agent '{instance_name}' not in config")
        if self.session is None:
            raise RuntimeError(
                "Session not initialized - call initialize_session() first"
            )

        agent_config = self.agents[instance_name]

        return AgentAcquisitionRequest(
            session=self.session,
            settings=self.settings,
            camera_config=agent_config.camera_config,
        )

    def to_dict(self) -> dict[str, Any]:
        # TODO: check how to avoid this overwrite of configmixin.to_dict
        """Override to exclude session by default."""
        if not isinstance(self, BaseModel):
            raise TypeError("ConfigMixin must be used with BaseModel")

        data = cast("BaseModel", self).model_dump(
            mode="json",
            exclude={"session"},  # Exclude session in normal serialization
        )
        return ConfigMixin._serialize_types(data)

    def to_session_metadata_yaml(self, path: Path | str) -> None:
        # TODO: check how to make flow more obvious, now hidden in method names
        """Save with session for documentation."""
        if self.session is None:
            raise RuntimeError("No session to document")

        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)

        # Include session explicitly
        data = cast("BaseModel", self).model_dump(mode="json")

        with path.open("w") as f:
            yaml.dump(
                ConfigMixin._serialize_types(data),
                f,
                default_flow_style=False,
                sort_keys=False,
            )


# Agent API request model for Acquisition


class AgentAcquisitionRequest(ConfigMixin, StrictModel):
    """What gets POSTed to agent."""

    session: AcquisitionSession
    settings: AcquisitionSettings
    camera_config: CameraConfig

    @model_validator(mode="after")
    def _location_inside_data_dir(self) -> Self:
        check_acquisition_location(
            self.session.acquisition_path, self.session.acquisition_name
        )
        return self


class AcquisitionDebugInfo(ConfigMixin, BaseModel):
    actual_framerate: float | None = None
    frames: int | None = None
    seconds_since_last_frame: float | None = None
    max_frame_gap_ms: float | None = None
    frame_gaps: int | None = None
    frames_missed: int | None = None
    ttl_out_dropped: int | None = None
    frame_callback_errors: int = 0


class AgentState(StrEnum):
    """What the agent's acquisition is doing.

    Derived on each read from the acquisition process (alive or not), the camera
    phase it publishes in its status (``status``) and the command in flight; see
    ``AcquisitionProcessManager.state``.

    ``failed``: the acquisition process died, did not exit after a stop and may
    still hold the camera, or its camera is in ``error``; a new init is refused
    until ``POST /agent/acquisition/reset`` clears it.
    """

    IDLE = "idle"
    INITIALIZING = "initializing"
    READY = "ready"
    PREVIEWING = "previewing"
    RECORDING = "recording"
    STOPPING = "stopping"
    FAILED = "failed"


class SessionResult(StrEnum):
    """How an acquisition ended (``LastSession.result``)."""

    # Stopped by request, its files saved
    STOPPED = "stopped"
    # Stopped by the agent at max_recording_duration_sec, its files saved
    MAX_DURATION = "max_duration"
    # Init or stop failed (including a recording without frames, whose files are
    # saved: see ``LastSession.saved``)
    FAILED = "failed"
    # The acquisition process exited by itself
    DIED = "died"
    # Ended by ``POST /agent/acquisition/reset``
    RESET = "reset"


class LastSession(BaseModel):
    """The agent's most recent acquisition, kept after its process has gone."""

    acquisition_uuid: UUID | None = None
    acquisition_name: str | None = None
    started: datetime | None = None
    ended: datetime | None = None
    result: SessionResult | None = None
    error: str | None = None
    # Whether the stop that ended it saved the files (also a reset's stop, and a
    # recording without frames); False while running and when it died or failed
    saved: bool = False
    # What ended it: stop, max_duration, reset, shutdown, init or died
    reason: str | None = None


class AcquisitionStatusResponse(ConfigMixin, BaseModel):
    # running bool for flexible use in API response
    running: bool = Field(default=False)
    response_error: str | None = Field(default=None)

    acquisition_uuid: UUID | None = Field(default=None)
    instance_name: str | None = Field(default=None)
    status: str | None = Field(default=None)
    camera_error: str | None = Field(default=None)

    debug_info: AcquisitionDebugInfo | None = Field(default=None)
    # Seconds since the acquisition process last published its status; the reply is
    # that snapshot, so it never waits on a busy process.
    heartbeat_age_s: float | None = Field(default=None)
    agent_state: AgentState | None = Field(default=None)
    last_session: LastSession | None = Field(default=None)
    # The agent's latest camera selftest (POST /agent/acquisition/selftest)
    last_selftest: SelftestResult | None = Field(default=None)


class AcquisitionConfigsResponse(BaseModel):
    running: bool = Field(default=False)
    response_error: str | None = Field(default=None)

    session: AcquisitionSession | None = Field(default=None)
    settings: AcquisitionSettings | None = Field(default=None)
    paths: AcquisitionPaths | None = Field(default=None)
    camera_config: CameraConfig | None = Field(default=None)
    camera_controls: dict[str, Any] | None = Field(default=None)
