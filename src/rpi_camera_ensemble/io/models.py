from __future__ import annotations

from pathlib import Path
from typing import Generic, TypeVar

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")


class RCEFile(BaseModel, Generic[T]):
    """Typed file slot tracking whether a session file is present, loaded, or errored.

    ``available`` is set during discovery; ``loaded`` is populated after reading.
    Use ``is_present``, ``is_loaded``, and ``has_error`` to branch on state.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    available: Path | None = None
    loaded: T | None = None
    error: str | None = None

    @property
    def is_present(self) -> bool:
        return self.available is not None

    @property
    def is_loaded(self) -> bool:
        return self.loaded is not None

    @property
    def has_error(self) -> bool:
        return self.error is not None

    def __repr__(self) -> str:
        path_str = self.available.name if self.available else "None"
        loaded_str = repr(self.loaded) if self.loaded is not None else "not loaded"
        return f"RCEFile(path={path_str!r}, loaded={loaded_str})"


class TTLData(BaseModel):
    """Arrays from a TTL npz file.

    ttl_out:        sensor_ts (int64 ns), monotonic_ts (int64 ns)
    ttl_in:         timestamp (float64 s), data (int/level)
    debug_ttl_tx:   timestamp (float64 s), data (object, event labels)
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    sensor_ts: np.ndarray | None = None
    monotonic_ts: np.ndarray | None = None
    timestamp: np.ndarray | None = None
    data: np.ndarray | None = None

    @classmethod
    def from_npz(cls, path: Path) -> TTLData:
        npz = np.load(path, allow_pickle=True)
        return cls(**{k: npz[k] for k in npz.files})

    def __len__(self) -> int:
        first = next(
            (v for v in (self.sensor_ts, self.timestamp) if v is not None), None
        )
        return len(first) if first is not None else 0

    def __repr__(self) -> str:
        keys = [
            k
            for k in ("sensor_ts", "monotonic_ts", "timestamp", "data")
            if getattr(self, k) is not None
        ]
        return f"TTLData(n={len(self)}, keys={keys})"


class ConductorData(BaseModel):
    """File slots for the conductor component of a session directory.

    Contains ``cfg`` (conductor YAML) and ``ensemble`` (ensemble YAML with session).
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    timestamp: str
    cfg: RCEFile[dict] = Field(default_factory=RCEFile)
    ensemble: RCEFile[dict] = Field(default_factory=RCEFile)


class AgentData(BaseModel):
    """File slots for one agent in a session directory.

    Slots: ``ttl_out`` (sensor timestamps), ``ttl_in`` (external trigger edges),
    ``video_h264`` (raw H264 stream), plus debug metadata files.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    agent_id: str
    timestamp: str
    debug_acq_meta: RCEFile[dict] = Field(default_factory=RCEFile)
    debug_ttl_tx: RCEFile[TTLData] = Field(default_factory=RCEFile)
    ttl_in: RCEFile[TTLData] = Field(default_factory=RCEFile)
    ttl_out: RCEFile[TTLData] = Field(default_factory=RCEFile)
    video_h264: RCEFile[None] = Field(default_factory=RCEFile)
    video_mp4: RCEFile[None] = Field(default_factory=RCEFile)
