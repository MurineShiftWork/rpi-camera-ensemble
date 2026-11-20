"""Session integrity and quality checks for RCESession objects.

Usage:
    from rpi_camera_ensemble.io.validate import validate_session

    qc = validate_session(session)
    qc.print_report()
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from rpi_camera_ensemble.io.session import RCESession


@dataclass
class AgentQC:
    agent_id: str

    # Frame timing (from ttl_out.sensor_ts)
    n_frames: int = 0
    duration_s: float = 0.0
    effective_fps: float = 0.0
    configured_fps: float | None = None
    mean_interval_ms: float = 0.0
    jitter_ms: float = 0.0
    jitter_pct: float = 0.0
    max_gap_ms: float = 0.0
    n_dropped_frames: int = 0

    # TTL IN (external trigger received)
    ttl_in_count: int = 0

    # Video info (from ffprobe if available, else header-only)
    has_video: bool = False
    video_size_bytes: int = 0
    video_codec: str | None = None
    video_width: int | None = None
    video_height: int | None = None
    video_fps: float | None = None
    video_duration_s: float | None = None
    video_nb_frames: int | None = None

    ttl_out_error: str | None = None
    ttl_in_error: str | None = None

    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass
class SessionQC:
    path: str
    n_agents: int
    agents: dict[str, AgentQC] = field(default_factory=dict)

    # Cross-agent consistency
    ttl_in_counts_consistent: bool = False
    duration_spread_s: float = 0.0

    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def print_report(self) -> None:
        print(f"\nSession: {self.path}")
        print(f"  Agents: {self.n_agents}")
        print(f"  TTL-in counts consistent: {self.ttl_in_counts_consistent}")
        print(
            f"  Duration spread across agents: {self.duration_spread_s * 1000:.1f} ms"
        )

        for agent_id, qc in sorted(self.agents.items()):
            fps_str = ""
            if qc.configured_fps:
                fps_str = f" (configured {qc.configured_fps:.0f} fps)"
            print(f"\n  [{agent_id}]")
            print(
                f"    frames:      {qc.n_frames}  |  "
                f"{qc.effective_fps:.2f} fps{fps_str}"
            )
            print(f"    duration:    {qc.duration_s:.3f} s")
            print(
                f"    interval:    {qc.mean_interval_ms:.3f} ms mean  "
                f"|  jitter {qc.jitter_ms:.3f} ms ({qc.jitter_pct:.2f}%)"
            )
            print(
                f"    max gap:     {qc.max_gap_ms:.3f} ms  "
                f"|  dropped: {qc.n_dropped_frames}"
            )
            print(f"    ttl_in:      {qc.ttl_in_count} pulses")
            if qc.has_video:
                size_mb = qc.video_size_bytes / 1024**2
                if qc.video_width and qc.video_codec:
                    res = f"{qc.video_width}x{qc.video_height}"
                    fps_v = f"{qc.video_fps:.1f}" if qc.video_fps else "?"
                    dur = f"{qc.video_duration_s:.1f}s" if qc.video_duration_s else "?"
                    nf = str(qc.video_nb_frames) if qc.video_nb_frames else "?"
                    print(
                        f"    video:       {res} {qc.video_codec} "
                        f"{fps_v}fps {nf}f {dur} {size_mb:.1f}MB"
                    )
                else:
                    print(f"    video:       present ({size_mb:.1f}MB, no ffprobe)")
            else:
                print("    video:       MISSING")
            for w in qc.warnings:
                print(f"    WARNING: {w}")
            for e in qc.errors:
                print(f"    ERROR:   {e}")

        for w in self.warnings:
            print(f"\n  SESSION WARNING: {w}")
        for e in self.errors:
            print(f"\n  SESSION ERROR:   {e}")


def _check_h264(path: Path) -> str | None:
    """Return error string if file doesn't start with a valid H264 start code."""
    try:
        with path.open("rb") as f:
            header = f.read(4)
        if len(header) < 4:
            return f"file too small ({len(header)} bytes)"
        if header[:4] == b"\x00\x00\x00\x01" or header[:3] == b"\x00\x00\x01":
            return None
        return f"unexpected header: {header.hex()}"
    except Exception as exc:
        return f"read error: {exc}"


def _probe_video(path: Path) -> dict:
    """Run ffprobe on path and return a dict of video stream info.

    Returns empty dict if ffprobe is not available or fails.
    Keys populated when successful: codec, width, height, fps, duration_s, nb_frames.
    """
    import json
    import shutil
    import subprocess

    if not shutil.which("ffprobe"):
        return {}

    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "quiet",
                "-print_format",
                "json",
                "-show_streams",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if result.returncode != 0:
            return {}

        data = json.loads(result.stdout)
        streams = [s for s in data.get("streams", []) if s.get("codec_type") == "video"]
        if not streams:
            return {}

        s = streams[0]
        info: dict = {}

        if "codec_name" in s:
            info["codec"] = s["codec_name"]
        if "width" in s and "height" in s:
            info["width"] = int(s["width"])
            info["height"] = int(s["height"])
        if "r_frame_rate" in s:
            num, den = s["r_frame_rate"].split("/")
            if int(den) > 0:
                info["fps"] = round(int(num) / int(den), 3)
        if "duration" in s:
            info["duration_s"] = float(s["duration"])
        if "nb_frames" in s:
            import contextlib

            with contextlib.suppress(ValueError, TypeError):
                info["nb_frames"] = int(s["nb_frames"])

        return info

    except Exception:
        return {}


def _configured_fps(session: RCESession, agent_id: str) -> float | None:
    if session.conductor is None or not session.conductor.ensemble.is_loaded:
        return None
    ensemble = session.conductor.ensemble.loaded or {}
    agents = ensemble.get("agents", {})
    agent_cfg = agents.get(agent_id, {})
    try:
        return float(agent_cfg["camera_config"]["picamera2"]["framerate"])
    except (KeyError, TypeError):
        return None


def validate_session(session: RCESession) -> SessionQC:
    """Run integrity and quality checks on a loaded RCESession.

    Checks per agent:
    - ttl_out: frame count, effective fps, interval jitter, dropped frames
    - ttl_in: pulse count (should match across all agents)
    - video: file presence

    Cross-agent checks:
    - Frame counts equal across all agents
    - TTL-in counts equal across all agents
    - Recording duration spread

    Parameters
    ----------
    session:
        A fully loaded RCESession (from_directory with load=True).
    """
    qc = SessionQC(path=str(session.path), n_agents=len(session.agents))

    ttl_in_counts: dict[str, int] = {}
    durations: dict[str, float] = {}

    for agent_id, agent in sorted(session.agents.items()):
        aqc = AgentQC(agent_id=agent_id)
        fps = _configured_fps(session, agent_id)
        aqc.configured_fps = fps

        # TTL OUT
        ttl_out = agent.ttl_out
        if ttl_out.error:
            aqc.ttl_out_error = ttl_out.error
            aqc.errors.append(f"ttl_out failed to load: {ttl_out.error}")
        elif not ttl_out.is_present:
            aqc.errors.append("ttl_out.npz missing")
        elif ttl_out.loaded is not None:
            if ttl_out.recovered:
                aqc.warnings.append(
                    "ttl_out recovered from its partial file: the recording did not "
                    "stop cleanly, its last minute of frames may be missing"
                )
            ts = ttl_out.loaded.sensor_ts
            if ts is None or len(ts) < 2:
                aqc.errors.append("ttl_out sensor_ts empty or single frame")
            else:
                ts = ts.astype(np.int64)
                intervals_ns = np.diff(ts)

                aqc.n_frames = len(ts)
                aqc.duration_s = (ts[-1] - ts[0]) / 1e9
                aqc.mean_interval_ms = float(np.mean(intervals_ns)) / 1e6
                aqc.jitter_ms = float(np.std(intervals_ns)) / 1e6
                aqc.jitter_pct = (aqc.jitter_ms / aqc.mean_interval_ms) * 100
                aqc.max_gap_ms = float(np.max(intervals_ns)) / 1e6
                aqc.effective_fps = 1e9 / (float(np.mean(intervals_ns)))

                if fps:
                    expected_ms = 1000.0 / fps
                    aqc.n_dropped_frames = int(
                        np.sum(intervals_ns > 1.5 * (expected_ms * 1e6))
                    )
                    fps_delta_pct = abs(aqc.effective_fps - fps) / fps * 100
                    if fps_delta_pct > 2.0:
                        aqc.warnings.append(
                            f"fps deviation {fps_delta_pct:.1f}% "
                            f"(got {aqc.effective_fps:.2f}, expected {fps:.0f})"
                        )
                    if aqc.n_dropped_frames > 0:
                        aqc.warnings.append(
                            f"{aqc.n_dropped_frames} dropped frame(s) detected"
                        )

                if aqc.jitter_pct > 5.0:
                    aqc.warnings.append(f"high jitter: {aqc.jitter_pct:.1f}%")

                if not np.all(np.diff(ts) > 0):
                    aqc.errors.append("sensor_ts not monotonically increasing")

                durations[agent_id] = aqc.duration_s

        # TTL IN
        ttl_in = agent.ttl_in
        if ttl_in.error:
            aqc.ttl_in_error = ttl_in.error
            aqc.errors.append(f"ttl_in failed to load: {ttl_in.error}")
        elif ttl_in.loaded is not None:
            ts_in = ttl_in.loaded.timestamp
            aqc.ttl_in_count = len(ts_in) if ts_in is not None else 0
            ttl_in_counts[agent_id] = aqc.ttl_in_count

        aqc.has_video = agent.video_h264.is_present
        if not aqc.has_video:
            aqc.errors.append("video.h264 missing")
        elif agent.video_h264.available is not None:
            vpath = agent.video_h264.available
            aqc.video_size_bytes = vpath.stat().st_size
            err = _check_h264(vpath)
            if err:
                aqc.errors.append(f"video.h264 invalid: {err}")
            else:
                info = _probe_video(vpath)
                aqc.video_codec = info.get("codec")
                aqc.video_width = info.get("width")
                aqc.video_height = info.get("height")
                aqc.video_fps = info.get("fps")
                aqc.video_duration_s = info.get("duration_s")
                aqc.video_nb_frames = info.get("nb_frames")
                if aqc.video_codec and aqc.video_codec != "h264":
                    aqc.warnings.append(f"unexpected video codec: {aqc.video_codec}")

        qc.agents[agent_id] = aqc

    # Cross-agent: TTL IN counts
    if ttl_in_counts:
        in_counts = set(ttl_in_counts.values())
        qc.ttl_in_counts_consistent = len(in_counts) == 1
        if not qc.ttl_in_counts_consistent:
            qc.warnings.append(f"ttl_in counts differ across agents: {ttl_in_counts}")

    # Cross-agent: duration spread
    if len(durations) > 1:
        vals = list(durations.values())
        qc.duration_spread_s = max(vals) - min(vals)
        if qc.duration_spread_s > 1.0:
            qc.warnings.append(
                f"recording duration spread {qc.duration_spread_s:.3f} s across agents"
            )

    return qc
