"""Discovery and loading logic for RCE session directories.

File naming convention (``rpi_camera_ensemble.naming``):
    {basename}.rce.{component}.{timestamp}.{filetype}

The basename is opaque to this module. ``component`` is ``conductor`` or any agent
name. ``timestamp`` is the session start time, shared by every file of one run: a
directory can hold several runs (an acquisition restarted under the same path), and
a session is always one of them, never a mix.

Usage:
    from rpi_camera_ensemble.io import RCESession

    session = RCESession.from_directory("/path/to/session_dir")
    session = RCESession.from_directory("/path/to/session_dir", load=False)
    session = RCESession.from_directory(path, run="20260101120000")
    session.runs                                 # every run in the directory

    session.agents["cam01"].ttl_out.loaded    # TTLData | None
    session.conductor.ensemble.loaded            # dict | None
    session.summary()
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from rpi_camera_ensemble import naming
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
    naming.CONDUCTOR_CFG: _SlotSpec("conductor", "cfg", _load_yaml),
    naming.ENSEMBLE: _SlotSpec("conductor", "ensemble", _load_yaml),
    naming.DEBUG_ACQ_META: _SlotSpec("agent", "debug_acq_meta", None),
    naming.DEBUG_TTL_TX: _SlotSpec("agent", "debug_ttl_tx", TTLData.from_npz),
    naming.TTL_IN: _SlotSpec("agent", "ttl_in", TTLData.from_npz),
    naming.TTL_OUT: _SlotSpec("agent", "ttl_out", TTLData.from_npz),
    naming.VIDEO: _SlotSpec("agent", "video_h264", None),
    naming.VIDEO_MP4: _SlotSpec("agent", "video_mp4", None),
    # Left behind by a recording that did not stop cleanly; fills the slot only when
    # the final file is missing (the slot is then marked ``recovered``).
    naming.TTL_IN_PARTIAL: _SlotSpec("agent", "ttl_in", TTLData.from_partial),
    naming.TTL_OUT_PARTIAL: _SlotSpec("agent", "ttl_out", TTLData.from_partial),
}
_PARTIALS = frozenset({naming.TTL_IN_PARTIAL, naming.TTL_OUT_PARTIAL})


_CORE_AGENT_SLOTS = ("ttl_out", "ttl_in", "video_h264")


def _scan(directory: Path) -> list[tuple[Path, naming.RceFileName]]:
    """Every rce file in ``directory`` whose type the reader knows, sorted."""
    found = []
    for filepath in sorted(directory.iterdir()):
        if not filepath.is_file():
            continue
        name = naming.parse_file_name(filepath.name)
        if name is None or name.filetype not in _SLOTS:
            continue
        # a conductor file type under an agent name (or the reverse) is not ours
        if (_SLOTS[name.filetype].component_type == "conductor") != name.is_conductor:
            continue
        found.append((filepath, name))
    return found


def _load_component(component: ConductorData | AgentData) -> None:
    expected = "conductor" if isinstance(component, ConductorData) else "agent"
    for filetype, spec in _SLOTS.items():
        if spec.component_type != expected or spec.loader is None:
            continue
        slot: RCEFile = getattr(component, spec.slot_name)
        if slot.available is None or slot.recovered != (filetype in _PARTIALS):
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
    load their contents. Access data via ``session.agents["cam01"].ttl_out.loaded``
    or ``session.conductor.ensemble.loaded``. ``run`` is the run (start timestamp)
    the session holds, ``runs`` every run found in the directory.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    path: Path
    run: str | None = None
    runs: list[str] = Field(default_factory=list)
    conductor: ConductorData | None = None
    agents: dict[str, AgentData] = Field(default_factory=dict)

    @classmethod
    def from_directory(
        cls, directory: str | Path, *, load: bool = True, run: str | None = None
    ) -> RCESession:
        """Discover (and optionally load) the .rce. files of one run in directory.

        Parameters
        ----------
        directory:
            Session directory to scan.
        load:
            If True (default), load all files that have a loader.
            Pass False to populate only available paths without reading data.
        run:
            Start timestamp (``YYYYmmddHHMMSS``) of the run to read. Default: the
            latest run; a warning names the others if there are several.

        Raises
        ------
        NotADirectoryError
            If ``directory`` does not exist or is not a directory.
        ValueError
            If ``run`` is given and the directory has no files of that run.
        """
        directory = Path(directory)
        if not directory.is_dir():
            raise NotADirectoryError(directory)

        files = _scan(directory)
        runs = sorted({name.run for _, name in files})
        if run is None:
            run = runs[-1] if runs else None
            if len(runs) > 1:
                log.warning(
                    "%s holds %d runs %s; reading the latest, %s (pass run= to "
                    "choose another)",
                    directory,
                    len(runs),
                    runs,
                    run,
                )
        elif run not in runs:
            raise ValueError(f"no run {run!r} in {directory}; runs found: {runs}")

        session = cls(path=directory, run=run, runs=runs)
        session._discover([(p, n) for p, n in files if n.run == run])
        if load:
            session._load_all()
        return session

    def _discover(self, files: list[tuple[Path, naming.RceFileName]]) -> None:
        for filepath, name in files:
            spec = _SLOTS[name.filetype]
            component = name.component
            timestamp = name.timestamp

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
                partial = name.filetype in _PARTIALS
                if partial and slot.available is not None and not slot.recovered:
                    continue  # the final file is there; the partial is a leftover
                slot.available = filepath
                slot.recovered = partial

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
