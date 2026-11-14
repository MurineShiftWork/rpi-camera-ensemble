import logging
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from rpi_camera_ensemble.agent.maintenance_threads import (
    MAX_LOG_LINES,
    MaintenanceLogCheck,
    log_files,
)


def _write(path: Path, size: int, mtime: float) -> Path:
    path.write_bytes(b"x" * size)
    os.utime(path, (mtime, mtime))
    return path


def _check(log_dir: Path, max_bytes: int) -> MaintenanceLogCheck:
    return MaintenanceLogCheck(
        log_dir=log_dir,
        max_dir_size_bytes=max_bytes,
        check_interval=1,
        shutdown_event=threading.Event(),
        logger=logging.getLogger("test-log-maintenance"),
    )


def test_log_files_include_rotated_backups(tmp_path):
    _write(tmp_path / "rce--agent--a.log.2", 1, 100)
    _write(tmp_path / "rce--agent--a.log.1", 1, 200)
    _write(tmp_path / "rce--agent--a.log", 1, 300)
    _write(tmp_path / "notes.txt", 1, 50)
    _write(tmp_path / "rce--agent--a.log.tmp", 1, 50)
    names = [f.name for f in log_files(tmp_path)]
    assert names == ["rce--agent--a.log.2", "rce--agent--a.log.1", "rce--agent--a.log"]


def test_log_files_skip_a_file_removed_by_rotation(tmp_path, monkeypatch):
    _write(tmp_path / "a.log.1", 1, 100)
    gone = _write(tmp_path / "a.log.2", 1, 50)
    _write(tmp_path / "a.log", 1, 200)
    real_stat = Path.stat

    def stat(self, *args, **kwargs):
        if self == gone:
            raise FileNotFoundError(self)
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    assert [f.name for f in log_files(tmp_path)] == ["a.log.1", "a.log"]


def test_purge_deletes_oldest_rotated_files_first(tmp_path):
    _write(tmp_path / "old.log.2", 100, 100)
    _write(tmp_path / "old.log.1", 100, 200)
    _write(tmp_path / "old.log", 100, 300)
    _check(tmp_path, max_bytes=150)._purge_oldest()
    assert [f.name for f in log_files(tmp_path)] == ["old.log"]


def test_purge_keeps_the_file_being_written(tmp_path):
    current = _write(tmp_path / "current.log", 500, 100)
    _write(tmp_path / "newer.log.1", 100, 200)
    handler = logging.FileHandler(current)
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        _check(tmp_path, max_bytes=10)._purge_oldest()
    finally:
        root.removeHandler(handler)
        handler.close()
    assert current.exists()
    assert not (tmp_path / "newer.log.1").exists()


def test_purge_leaves_a_dir_under_the_limit(tmp_path):
    _write(tmp_path / "a.log.1", 10, 100)
    _write(tmp_path / "a.log", 10, 200)
    _check(tmp_path, max_bytes=100)._purge_oldest()
    assert len(log_files(tmp_path)) == 2


# ---------------------------------------------------------------------------
# GET /agent/logs
# ---------------------------------------------------------------------------


def _load_logs(log_dir: Path, limit: int) -> dict[str, str]:
    pytest.importorskip("fastapi")
    from rpi_camera_ensemble.agent.agent import Agent

    fake = SimpleNamespace(config=SimpleNamespace(log_dir=log_dir))
    return Agent.load_logs(fake, limit=limit)  # type: ignore[arg-type]


def test_load_logs_returns_the_last_lines_across_rotated_files(tmp_path):
    (tmp_path / "a.log.1").write_text("1\n2\n3\n")
    (tmp_path / "a.log").write_text("4\n5\n")
    os.utime(tmp_path / "a.log.1", (100, 100))
    os.utime(tmp_path / "a.log", (200, 200))
    assert _load_logs(tmp_path, limit=3) == {"a.log.1": "3\n", "a.log": "4\n5\n"}
    assert list(_load_logs(tmp_path, limit=3)) == ["a.log.1", "a.log"]
    assert _load_logs(tmp_path, limit=1) == {"a.log": "5\n"}


@pytest.mark.parametrize(
    ("query", "status", "limit"),
    [
        ("", 200, 200),
        ("?limit=7", 200, 7),
        (f"?limit={MAX_LOG_LINES}", 200, MAX_LOG_LINES),
        (f"?limit={MAX_LOG_LINES + 1}", 422, None),
        ("?limit=0", 422, None),
    ],
)
def test_logs_route_bounds_the_limit(query, status, limit):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from rpi_camera_ensemble.agent.api.factory import create_api

    seen: list[int] = []

    class _Stub:
        def agent_logs(self, limit: int) -> dict[str, str]:
            seen.append(limit)
            return {}

    app = create_api()
    app.state.agent_interface = _Stub()
    r = TestClient(app).get(f"/api/v1/agent/logs{query}")
    assert r.status_code == status
    assert seen == ([limit] if limit is not None else [])
