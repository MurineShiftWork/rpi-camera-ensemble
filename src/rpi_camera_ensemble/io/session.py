"""Discovery and loading logic for RCE session directories.

File naming convention:
    {anything}.rce.{component}.{timestamp}.{suffix}

The prefix before .rce. is opaque to this module — only the namespace
and extension parts are the rce package's concern.

Usage:
    from rpi_camera_ensemble.io import RCESession

    session = RCESession.from_directory("/path/to/session_dir")
    session = RCESession.from_directory("/path/to/session_dir", load=False)

    session.agents["cam01"].ttl_out.loaded    # TTLData | None
    session.conductor.ensemble.loaded            # dict | None
    session.summary()
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from rpi_camera_ensemble.io.models import AgentData, ConductorData, RCEFile, TTLData

log = logging.getLogger(__name__)


def _load_yaml(path: Path) -> dict[str, Any]:
    with path.open("r") as fh:
        return yaml.safe_load(fh) or {}


class _SlotSpec:
    __slots__ = ("component_type", "slot_name", "loader")

    def __init__(self, component_type: str, slot_name: str, loader) -> None:
        self.component_type = component_type
        self.slot_name = slot_name
        self.loader = loader


_SLOTS: dict[str, _SlotSpec] = {
    "cfg.yaml": _SlotSpec("conductor", "cfg", _load_yaml),
    "ensemble.yaml": _SlotSpec("conductor", "ensemble", _load_yaml),
    "debug_acq_meta.yaml": _SlotSpec("agent", "debug_acq_meta", None),
    "debug_ttl_tx.npz": _SlotSpec("agent", "debug_ttl_tx", TTLData.from_npz),
    "ttl_in.npz": _SlotSpec("agent", "ttl_in", TTLData.from_npz),
    "ttl_out.npz": _SlotSpec("agent", "ttl_out", TTLData.from_npz),
    "video.h264": _SlotSpec("agent", "video_h264", None),
    "video.h264.mp4": _SlotSpec("agent", "video_mp4", None),
}

# Match any file containing the .rce. namespace — prefix is opaque.
_FILE_RE: re.Pattern = re.compile(
    r"^.+\.rce\.(?P<component>conductor|rpi-[^.]+)"
    r"\.(?P<timestamp>\d{14})\.(?P<rest>.+)$"
)


_CORE_AGENT_SLOTS = ("ttl_out", "ttl_in", "video_h264")


def _load_component(component: ConductorData | AgentData) -> None:
    expected = "conductor" if isinstance(component, ConductorData) else "agent"
    for spec in _SLOTS.values():
        if spec.component_type != expected or spec.loader is None:
            continue
        slot: RCEFile = getattr(component, spec.slot_name)
        if slot.available is None:
            continue
        try:
            slot.loaded = spec.loader(slot.available)
        except Exception as e:
            slot.error = f"{type(e).__name__}: {e}"
            log.debug(
                "load error %s/%s: %s",
                getattr(component, "agent_id", "conductor"),
                spec.slot_name,
                e,
            )


def _slot_summary(component: ConductorData | AgentData) -> dict[str, dict]:
    return {
        name: {
            "present": slot.is_present,
            "loaded": slot.is_loaded,
            "error": slot.error,
        }
        for name in component.model_fields
        if isinstance((slot := getattr(component, name)), RCEFile)
    }


class RCESession(BaseModel):
    """Discovered and optionally loaded RCE session from a single output directory.

    Use ``RCESession.from_directory(path)`` to scan for ``.rce.`` files and
    load their contents. Access data via ``session.agents["rpi-N"].ttl_out.loaded``
    or ``session.conductor.ensemble.loaded``.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    path: Path
    conductor: ConductorData | None = None
    agents: dict[str, AgentData] = Field(default_factory=dict)

    @classmethod
    def from_directory(cls, directory: str | Path, *, load: bool = True) -> RCESession:
        """Discover (and optionally load) all .rce. files in directory.

        Parameters
        ----------
        directory:
            Session directory to scan.
        load:
            If True (default), load all files that have a loader.
            Pass False to populate only available paths without reading data.
        """
        directory = Path(directory)
        if not directory.is_dir():
            raise NotADirectoryError(directory)

        session = cls(path=directory)
        session._discover()
        if load:
            session._load_all()
        return session

    def _discover(self) -> None:
        for filepath in sorted(self.path.iterdir()):
            if not filepath.is_file():
                continue

            m = _FILE_RE.match(filepath.name)
            if m is None:
                continue

            suffix = m.group("rest")
            if suffix not in _SLOTS:
                continue

            spec = _SLOTS[suffix]
            component = m.group("component")
            timestamp = m.group("timestamp")

            if spec.component_type == "conductor":
                if self.conductor is None:
                    self.conductor = ConductorData(timestamp=timestamp)
                slot: RCEFile = getattr(self.conductor, spec.slot_name)
                slot.available = filepath
            else:
                if component not in self.agents:
                    self.agents[component] = AgentData(
                        agent_id=component, timestamp=timestamp
                    )
                slot = getattr(self.agents[component], spec.slot_name)
                slot.available = filepath

        # Log completeness summary after discovery
        log.debug(repr(self))
        for agent_id, agent in sorted(self.agents.items()):
            missing = [s for s in _CORE_AGENT_SLOTS if not getattr(agent, s).is_present]
            if missing:
                log.debug("  %s: missing %s", agent_id, missing)
            else:
                log.debug("  %s: core files present", agent_id)

    def _load_all(self) -> None:
        if self.conductor is not None:
            _load_component(self.conductor)
        for agent in self.agents.values():
            _load_component(agent)
        errors = [
            f"{aid}/{s}"
            for aid, agent in self.agents.items()
            for s in _CORE_AGENT_SLOTS
            if getattr(agent, s).error
        ]
        if errors:
            log.debug("load errors: %s", errors)
        else:
            log.debug("all core slots loaded without errors")

    def summary(self) -> dict:
        """Human-readable nested dict of present/loaded/error state per slot."""
        out: dict = {"path": str(self.path), "conductor": None, "agents": {}}
        if self.conductor is not None:
            out["conductor"] = {
                "timestamp": self.conductor.timestamp,
                "slots": _slot_summary(self.conductor),
            }
        for aid, agent in self.agents.items():
            out["agents"][aid] = {
                "timestamp": agent.timestamp,
                "slots": _slot_summary(agent),
            }
        return out

    def __repr__(self) -> str:
        return (
            f"RCESession("
            f"path={self.path.name!r}, "
            f"conductor={'present' if self.conductor else 'absent'}, "
            f"agents={list(self.agents)}"
            f")"
        )
