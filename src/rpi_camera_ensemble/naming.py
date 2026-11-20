"""Names of the files an acquisition writes, shared by the writers and the reader.

Every file of a run is named::

    {basename}.rce.{component}.{timestamp}.{filetype}

``basename`` is the acquisition name and opaque to rce (it may contain dots).
``component`` is ``conductor`` or the agent's ``instance_name``. ``timestamp`` is the
session start time (``YYYYmmddHHMMSS``), the same on the conductor and on every agent
of one run, so it identifies the run: files of two runs in one directory differ in
it. ``filetype`` is one of the constants below (type and extension).

The agent (``AcquisitionPaths``), the conductor (config copies) and the reader
(``io.session``) all build or parse names here, so they cannot drift apart.
"""

import re
from dataclasses import dataclass
from datetime import datetime

NAMESPACE = "rce"
CONDUCTOR = "conductor"
TIMESTAMP_FORMAT = "%Y%m%d%H%M%S"

# Agent files
VIDEO = "video.h264"
VIDEO_MP4 = "video.h264.mp4"  # converted by the user, not by rce
METADATA = "meta_acq.yaml"
TTL_IN = "ttl_in.npz"
TTL_OUT = "ttl_out.npz"
# Rows appended during a recording, removed once the final file is saved; left
# behind only when the acquisition did not stop cleanly (see acquisition.checkpoint).
TTL_IN_PARTIAL = "ttl_in.partial"
TTL_OUT_PARTIAL = "ttl_out.partial"
DEBUG_ACQ_META = "debug_acq_meta.yaml"
DEBUG_TTL_TX = "debug_ttl_tx.npz"

# Conductor files
ENSEMBLE = "ensemble.yaml"
CONDUCTOR_CFG = "cfg.yaml"

# An agent name becomes one dot-free part of the file name and of log file names.
_AGENT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")

# The basename is greedy, so a basename containing ".rce." still parses; the
# component cannot contain a dot.
_FILE_RE = re.compile(
    rf"^(?P<basename>.+)\.{NAMESPACE}\.(?P<component>[^./]+)"
    r"\.(?P<timestamp>\d{14})\.(?P<filetype>.+)$"
)


def check_agent_name(name: str) -> str:
    """Return ``name`` if it can name an agent's files, else raise ``ValueError``.

    Letters, digits, ``-`` and ``_``, starting with a letter or digit (any host
    name works); ``conductor`` is taken by the conductor's files.
    """
    if not _AGENT_NAME_RE.match(name) or name == CONDUCTOR:
        raise ValueError(
            f"agent name {name!r} must be letters, digits, '-' or '_' "
            f"(starting with a letter or digit) and not {CONDUCTOR!r}"
        )
    return name


def timestamp_str(start_time: datetime) -> str:
    """The ``timestamp`` part for a session start time."""
    return start_time.strftime(TIMESTAMP_FORMAT)


def file_name(basename: str, component: str, timestamp: str, filetype: str) -> str:
    """Build the name of one file of a run.

    ``component`` is ``CONDUCTOR`` or an agent name; ``AgentConfig`` checks agent
    names with ``check_agent_name`` when it loads.
    """
    return f"{basename}.{NAMESPACE}.{component}.{timestamp}.{filetype}"


@dataclass(frozen=True)
class RceFileName:
    """Parts of an rce file name; ``run`` groups the files of one acquisition."""

    basename: str
    component: str
    timestamp: str
    filetype: str

    @property
    def run(self) -> str:
        return self.timestamp

    @property
    def is_conductor(self) -> bool:
        return self.component == CONDUCTOR

    def __str__(self) -> str:
        return (
            f"{self.basename}.{NAMESPACE}.{self.component}."
            f"{self.timestamp}.{self.filetype}"
        )


def parse_file_name(name: str) -> RceFileName | None:
    """Split an rce file name into its parts; None if it is not one."""
    m = _FILE_RE.match(name)
    if m is None:
        return None
    return RceFileName(**m.groupdict())
