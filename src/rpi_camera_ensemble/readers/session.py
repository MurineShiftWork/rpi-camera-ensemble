"""Public session loading API for RCE output directories.

This mirrors ``murineshiftwork.readers.load_session``: pass a session
directory, get back a structured, populated session object.

Usage:
    from rpi_camera_ensemble.readers import load_session

    session = load_session("/path/to/session_dir")
    session.agents["cam01"].ttl_out.loaded    # TTLData | None
    session.conductor.ensemble.loaded            # dict | None
"""

from __future__ import annotations

from pathlib import Path

from rpi_camera_ensemble.io.session import RCESession


def load_session(
    directory: str | Path, *, load: bool = True, run: str | None = None
) -> RCESession:
    """Load one RCE session directory and return a structured RCESession.

    This is the canonical, discoverable entry point for reading an RCE
    session from disk. It delegates to ``RCESession.from_directory`` and
    returns the same populated ``RCESession`` object.

    Parameters
    ----------
    directory:
        Path to the session directory (the directory containing the
        ``.rce.`` conductor and per-agent files).
    load:
        If True (default), load all files that have a loader. Pass False to
        populate only available paths without reading data.
    run:
        Start timestamp (``YYYYmmddHHMMSS``) of the run to read when the directory
        holds several; default the latest. ``session.runs`` lists them.

    Returns
    -------
    RCESession
        Discovered and (by default) loaded session. Access data via
        ``session.agents["rpi-N"].ttl_out.loaded`` or
        ``session.conductor.ensemble.loaded``.

    Raises
    ------
    NotADirectoryError
        If ``directory`` does not exist or is not a directory.
    ValueError
        If ``run`` is given and not found in the directory.
    """
    return RCESession.from_directory(directory, load=load, run=run)
