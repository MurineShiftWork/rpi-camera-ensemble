import csv
import logging
import sys
from pathlib import Path
from typing import Protocol

if sys.version_info >= (3, 11):
    from enum import StrEnum
else:
    from enum import Enum

    class StrEnum(str, Enum):
        pass


import numpy as np


class SaveFormat(StrEnum):
    CSV = ".csv"
    NPZ = ".npz"


def _resolve_filepath(filepath: Path, fmt: SaveFormat) -> Path:
    """Strip any existing format suffix and apply the target one."""
    other_formats = set(SaveFormat) - {fmt}
    if filepath.suffix in other_formats:
        filepath = filepath.with_suffix("")  # strip the wrong one
    if not filepath.name.endswith(fmt):
        filepath = Path(str(filepath) + fmt)  # append, don't replace
    return filepath


def _save_events_csv(filepath: Path, events: list[tuple]) -> None:
    with filepath.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["timestamp", "data"])
        writer.writerows(events)


def _save_events_npz(filepath: Path, events: list[tuple]) -> None:
    if events:
        arr = np.array(events, dtype=object)
        timestamps = arr[:, 0].astype(float)
        data = arr[:, 1].astype(np.uint8)  # TTL levels are 0/1
    else:
        timestamps = np.array([], dtype=float)
        data = np.array([], dtype=np.uint8)
    np.savez(
        filepath.with_suffix(""),  # np.savez appends .npz itself
        timestamp=timestamps,
        data=data,
    )


class HasEvents(Protocol):
    """Protocol defining the interface TTLDataMixin expects"""

    def get_events(self) -> list[tuple[float, str]]: ...

    def save_events(
        self: "HasEvents",
        filepath: str | Path,
        fmt: SaveFormat | str = SaveFormat.CSV,
    ) -> None: ...


class TTLDataMixin:
    """Mixin for TTL data saving functionality"""

    def save_events(
        self: HasEvents,
        filepath: str | Path,
        fmt: SaveFormat | str = SaveFormat.NPZ,
    ) -> None:
        """Save events to file.

        Args:
            filepath: Destination path. Extension is overridden by `fmt`.
            fmt: SaveFormat.CSV or SaveFormat.NPZ (default: CSV).
        """
        fmt = SaveFormat(f".{fmt.lower().lstrip('.')}")
        filepath = _resolve_filepath(Path(filepath), fmt)
        events_list = self.get_events()

        if filepath.exists():
            raise FileExistsError(f"File already exists: {filepath}")

        match fmt:
            case SaveFormat.CSV:
                _save_events_csv(filepath, events_list)
            case SaveFormat.NPZ:
                _save_events_npz(filepath, events_list)

        logging.info(f"Saved {len(events_list)} events to {filepath}")

    # # Save metadata file  # TODO: add as debug option? make file path configurable?
    # if write_metadata:
    #     meta_filepath = base_path.with_suffix(
    #         ".debug.meta.yaml"
    #     )
    #     if meta_filepath.exists():
    #         raise FileExistsError(f"File already exists: {meta_filepath}")
    #
    #     metadata = {
    #         attr: getattr(self, attr)
    #         for attr in self.metadata_attrs
    #         if hasattr(self, attr)
    #     }
    #     with meta_filepath.open("w") as f:
    #         yaml.dump(metadata, f, default_flow_style=False)
