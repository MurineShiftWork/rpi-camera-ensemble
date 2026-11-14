"""Atomic file writes for the timing files saved at the end of an acquisition.

A file is written under a hidden temporary name in the target directory, flushed and
fsynced, then renamed over the target (`os.replace`). A process killed halfway
through a save (stop budget exceeded, power loss) leaves either the complete file or
no file, never a truncated `.npz` that fails to load.
"""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Any

import numpy as np


def _fsync_dir(directory: Path) -> None:
    """Persist the rename itself; not supported on every platform or filesystem."""
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


@contextmanager
def atomic_open(path: str | Path, mode: str = "wb", **kwargs: Any) -> Iterator[IO]:
    """Open a temporary file that replaces `path` only when the block succeeds.

    On an exception the temporary file is removed and `path` is left untouched.
    """
    path = Path(path)
    tmp = path.with_name(f".{path.name}.tmp")
    try:
        with tmp.open(mode, **kwargs) as f:
            yield f
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(path)  # os.replace: atomic on POSIX
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    _fsync_dir(path.parent)


def atomic_savez(path: str | Path, **arrays: Any) -> Path:
    """`np.savez` with an atomic replace; returns the path written.

    Like `np.savez`, `.npz` is appended when `path` does not already end with it.
    """
    path = Path(path)
    if not path.name.endswith(".npz"):
        path = path.with_name(path.name + ".npz")
    with atomic_open(path, "wb") as f:
        np.savez(f, **arrays)
    return path
