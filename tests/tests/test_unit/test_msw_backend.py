"""RceBackend against a fake conductor: config checks and per-camera results."""

import logging
import time
from datetime import datetime
from importlib.metadata import entry_points

import pytest
import yaml

camera = pytest.importorskip("msw_plugin_api.camera")

from rpi_camera_ensemble.conductor.models import (  # noqa: E402
    AgentResult,
    AgentStatusResponse,
    EnsembleResult,
)
from rpi_camera_ensemble.integrations.msw import RceBackend  # noqa: E402

CameraConfigError = camera.CameraConfigError
CameraTarget = camera.CameraTarget
CameraUnitSpec = camera.CameraUnitSpec

AGENTS = {
    "cam_a": ("pi-a.example", "top"),
    "cam_b": ("pi-b.example", "side"),
    "cam_c": ("pi-c.example", "front"),
}
TARGET = CameraTarget(
    acqdir="/data/sub/video", basename="vid", host_relpath="sub/beh", host_name="beh"
)


class FakeConductor:
    """Records the calls; ``unreachable`` and ``refused`` agents fail setup,
    ``fail`` maps a command to the agents on which it fails."""

    instances: list["FakeConductor"] = []

    def __init__(
        self,
        config,
        ensemble_config,
        unreachable=(),
        refused=(),
        fail=None,
        frames=None,
        camera_errors=None,
        busy=None,
        camera_models=None,
        features=None,
        selftest_raises=False,
    ):
        self.config = config
        # per-agent camera models /agent/info reports; default one sensor each
        self.camera_models = camera_models or {}
        # per-agent capabilities.features; default none (an older agent)
        self.features = features or {}
        self.selftest_raises = selftest_raises
        # per-agent acquisition status fields of an acquisition left by another
        # session; cleared by reset, shared by the conductors of one backend
        self.busy = busy if busy is not None else {}
        self.recording = False
        # per-agent frame counts and camera errors the acquisition status reports
        self.frames = frames or {}
        self.camera_errors = camera_errors or {}
        self.ensemble_config = ensemble_config
        self.unreachable = set(unreachable)
        self.refused = set(refused)
        self.fail = fail or {}
        self.agents: dict[str, object] = {}
        self.calls: list[tuple] = []
        self.stopped = 0
        self._stop_sent = False
        FakeConductor.instances.append(self)

    def start(self):
        self.calls.append(("start",))

    def setup_agents(self, raise_on_failure=True):
        self.calls.append(("setup_agents", raise_on_failure))
        results = EnsembleResult()
        for name in self.ensemble_config.agents:
            if name in self.unreachable:
                results[name] = AgentResult(
                    agent_name=name,
                    success=False,
                    error=f"{name} not reachable",
                    error_code="unreachable",
                )
            elif name in self.refused:
                results[name] = AgentResult(
                    agent_name=name,
                    success=False,
                    error="agent speaks API schema version 2",
                    error_code="incompatible_agent",
                )
            else:
                self.agents.setdefault(name, object())
                models = self.camera_models.get(name, ["imx219"])
                info = {
                    "capabilities": {
                        "camera_models": models,
                        "features": self.features.get(name, []),
                    }
                }
                if models is None:
                    info = {}
                results[name] = AgentResult(agent_name=name, success=True, body=info)
        return results

    def agent_status(self):
        return [
            AgentStatusResponse(
                agent_name=name,
                ok=True,
                status={"status": {"api": True}},
                timestamp=datetime.now(),
            )
            for name in self.agents
        ]

    def acquisition_status(self):
        return {
            name: {
                "running": self.recording,
                "agent_state": "recording" if self.recording else "idle",
                **self.busy.get(name, {}),
                "camera_error": self.camera_errors.get(name, "No error"),
                "debug_info": {"frames": self.frames.get(name, 100)},
            }
            for name in self.agents
        }

    def _run(self, op, agents=None):
        results = EnsembleResult()
        for name in self.agents:
            if agents is not None and name not in agents:
                continue
            if name in self.fail.get(op, ()):
                results[name] = AgentResult(
                    agent_name=name,
                    success=False,
                    status_code=503,
                    error=f"{op} broke",
                    body={"success": False, "error": f"{op} broke"},
                )
            else:
                results[name] = AgentResult(agent_name=name, success=True)
        return results

    def initialize_acquisition(self, acquisition_path, acquisition_name, **kw):
        self.calls.append(("init", acquisition_path, acquisition_name, kw))
        self.ensemble_config.initialize_session(acquisition_path, acquisition_name)
        self._stop_sent = False
        return self._run("init", kw.get("agents"))

    def start_preview(self, **kw):
        self.calls.append(("preview", kw))
        return self._run("preview", kw.get("agents"))

    def start_recording(self, **kw):
        self.calls.append(("record", kw))
        self.recording = True
        return self._run("record", kw.get("agents"))

    @property
    def stop_pending(self):
        return self.ensemble_config.session is not None and not self._stop_sent

    def stop_acquisition(self, **kw):
        self.calls.append(("stop_acquisition", kw))
        self._stop_sent = True
        self.recording = False
        return self._run("stop")

    def selftest(self, agents=None, **kw):
        self.calls.append(("selftest", list(agents or []), kw))
        if self.selftest_raises:
            raise RuntimeError("event loop gone")
        results = self._run("selftest")
        for result in results.values():
            result.body = {
                **(result.body or {}),
                "selftest": {"ok": result.success, "frames": 10, "fps_measured": 50.0},
            }
        return EnsembleResult((n, results[n]) for n in agents or [] if n in results)

    def reset(self, **kw):
        self.calls.append(("reset", kw))
        results = self._run("reset")
        for name, result in results.items():
            if result.success:
                self.busy.pop(name, None)
        return results

    def stop(self):
        self.stopped += 1
        raise RuntimeError("cleanup failed")


@pytest.fixture
def ensemble_yaml(tmp_path):
    path = tmp_path / "ensemble.yaml"
    agents = {
        name: {"api_url": f"http://{host}:8876", "camera_config": {"description": d}}
        for name, (host, d) in AGENTS.items()
    }
    path.write_text(yaml.safe_dump({"agents": agents}))
    return str(path)


def make_backend(**fake):
    FakeConductor.instances.clear()
    return RceBackend(
        conductor_factory=lambda cfg, ens: FakeConductor(cfg, ens, **fake)
    )


def by_name(results):
    return {r.name: r for r in results}


# configure


def test_is_camera_backend_and_registered():
    backend = RceBackend()
    assert isinstance(backend, camera.CameraBackend)
    assert backend.acq_type == "video_rce"
    eps = entry_points(group=camera.CAMERA_ENTRY_POINT_GROUP)
    (ep,) = [ep for ep in eps if ep.name == "rce"]
    assert ep.value == "rpi_camera_ensemble.integrations.msw:RceBackend"


@pytest.mark.parametrize(
    ("settings", "units", "match"),
    [
        ({}, [], "'config'"),
        ({"config": "CFG", "port": 1}, [], "unknown"),
        ({"config": "/nonexistent.yaml"}, [], "cannot load"),
        ({"config": "CFG"}, [CameraUnitSpec("nope")], "exactly one agent"),
        (
            {"config": "CFG"},
            [CameraUnitSpec("top", hw_id="pi-b.example")],
            "does not match",
        ),
        ({"config": "CFG"}, [CameraUnitSpec("top", settings={"x": 1})], "settings"),
        ({"config": "CFG"}, [CameraUnitSpec("top"), CameraUnitSpec("top")], "unique"),
    ],
)
def test_configure_rejects(ensemble_yaml, settings, units, match):
    if settings.get("config") == "CFG":
        settings = {**settings, "config": ensemble_yaml}
    with pytest.raises(CameraConfigError, match=match):
        RceBackend().configure(settings, units)


def test_configure_error_does_not_echo_a_misspelt_token(tmp_path):
    path = tmp_path / "e.yaml"
    agents = {"cam_a": {"api_url": "pi-a:1", "camera_config": {}}}
    path.write_text(
        yaml.safe_dump({"agents": agents, "api_tokn": "example-secret-value"})
    )
    with pytest.raises(CameraConfigError, match="api_tokn") as exc:
        RceBackend().configure({"config": str(path)}, [])
    assert "example-secret-value" not in str(exc.value)


def test_configure_needs_descriptions_without_units(tmp_path):
    path = tmp_path / "e.yaml"
    path.write_text(
        yaml.safe_dump(
            {"agents": {"cam_a": {"api_url": "pi-a:1", "camera_config": {}}}}
        )
    )
    with pytest.raises(CameraConfigError, match="description"):
        RceBackend().configure({"config": str(path)}, [])


def test_units_select_agents(ensemble_yaml, tmp_path):
    backend = make_backend()
    backend.configure(
        {"config": ensemble_yaml, "data_dir": str(tmp_path)},
        [CameraUnitSpec(" side", hw_id="PI-B.example"), CameraUnitSpec("top")],
    )
    results = backend.preflight()
    (conductor,) = FakeConductor.instances
    # cam_c is named by no unit, so the conductor never sees it
    assert sorted(conductor.ensemble_config.agents) == ["cam_a", "cam_b"]
    assert conductor.config.data_dir == tmp_path
    assert [r.name for r in results] == [" side", "top"]
    assert all(r.state == "ready" and r.ok for r in results)
    assert results[0].extra["host"] == "pi-b.example"


def test_no_units_uses_all_agents_by_description(ensemble_yaml):
    backend = make_backend()
    backend.configure({"config": ensemble_yaml}, [])
    results = backend.preflight()
    assert sorted(r.name for r in results) == ["front", "side", "top"]
    assert FakeConductor.instances[0].config.data_dir is None


def test_output_dir_is_default_data_dir(ensemble_yaml, tmp_path):
    backend = RceBackend(
        output_dir=tmp_path, conductor_factory=lambda c, e: FakeConductor(c, e)
    )
    backend.configure({"config": ensemble_yaml}, [])
    FakeConductor.instances.clear()
    backend.preflight()
    assert FakeConductor.instances[0].config.data_dir == tmp_path


def test_token_setting_reaches_the_conductor_but_no_file(ensemble_yaml, tmp_path):
    backend = make_backend()
    backend.configure({"config": ensemble_yaml, "token": "example-token"}, [])
    backend.preflight()
    ensemble = FakeConductor.instances[0].ensemble_config
    assert ensemble.api_token.get_secret_value() == "example-token"
    ensemble.initialize_session("sub", "acq")
    ensemble.to_session_metadata_yaml(tmp_path / "s.yaml")
    assert "example-token" not in (tmp_path / "s.yaml").read_text()


def test_without_token_setting_the_conductor_uses_its_default(ensemble_yaml):
    backend = make_backend()
    backend.configure({"config": ensemble_yaml}, [])
    backend.preflight()
    assert FakeConductor.instances[0].ensemble_config.api_token is None


def test_unauthorized_reply_maps_to_its_code():
    from rpi_camera_ensemble.integrations.msw import _error_code

    result = AgentResult(agent_name="a", success=False, status_code=401, error="x")
    assert _error_code(result) == "unauthorized"


# preflight, start, stop


def test_preflight_reports_missing_agent(ensemble_yaml):
    backend = make_backend(unreachable={"cam_b"})
    backend.configure({"config": ensemble_yaml}, [])
    results = by_name(backend.preflight())
    assert results["side"].state == "missing"
    assert not results["side"].ok
    assert results["side"].error_code == "unreachable"
    assert results["top"].state == results["front"].state == "ready"

    # the missing agent is never sent an acquisition command
    started = by_name(backend.start(TARGET))
    conductor = FakeConductor.instances[0]
    assert "cam_b" not in conductor.agents
    assert "cam_b" not in conductor.ensemble_config.agents
    assert started["side"].state == "missing"
    assert started["top"].state == "recording"


def test_preflight_reports_refused_agent(ensemble_yaml):
    backend = make_backend(refused={"cam_c"})
    backend.configure({"config": ensemble_yaml}, [])
    results = by_name(backend.preflight())
    assert FakeConductor.instances[0].calls[1] == ("setup_agents", False)
    assert results["front"].state == "failed"
    assert results["front"].error_code == "incompatible_agent"
    assert "schema version" in results["front"].error
    assert results["top"].state == results["side"].state == "ready"

    started = by_name(backend.start(TARGET))
    conductor = FakeConductor.instances[0]
    assert "cam_c" not in conductor.ensemble_config.agents
    assert started["front"].state == "failed"
    assert started["front"].error_code == "incompatible_agent"
    assert started["top"].state == "recording"
    stopped = by_name(backend.stop("done"))
    assert stopped["front"].state == "failed"
    assert stopped["side"].state == "stopped"


STALE = {
    "running": True,
    "agent_state": "recording",
    "acquisition_uuid": "6f1c0b52-0000-4000-8000-000000000001",
    "last_session": {
        "acquisition_uuid": "6f1c0b52-0000-4000-8000-000000000001",
        "acquisition_name": "old_run",
        "started": "2026-11-23T10:00:00",
        "ended": None,
        "result": None,
    },
}


def test_preflight_fails_an_agent_left_recording(ensemble_yaml):
    dead = {**STALE, "running": False, "agent_state": "failed"}
    dead["last_session"] = {**STALE["last_session"], "result": "died"}
    old_agent = {"running": True, "agent_state": None}  # an older release
    backend = make_backend(busy={"cam_a": STALE, "cam_b": dead, "cam_c": old_agent})
    backend.configure({"config": ensemble_yaml}, [])
    results = by_name(backend.preflight())

    top = results["top"]
    assert (top.state, top.error_code) == ("failed", "agent_busy")
    assert "old_run" in top.error and STALE["acquisition_uuid"] in top.error
    assert "2026-11-23T10:00:00" in top.error
    assert "msw cameras reset --setup" in top.error
    assert top.extra["stale_acquisition_uuid"] == STALE["acquisition_uuid"]
    side = results["side"]
    assert (side.state, side.error_code) == ("failed", "agent_failed")
    assert "died" in side.error and "msw cameras reset" in side.error
    assert results["front"].error_code == "agent_busy"
    # preflight never ends the stale acquisition
    assert not any(c[0] == "reset" for c in FakeConductor.instances[0].calls)


def test_reset_ends_every_acquisition(ensemble_yaml):
    backend = make_backend(
        busy={"cam_a": STALE, "cam_b": STALE},
        unreachable={"cam_c"},
        fail={"reset": {"cam_b"}},
    )
    backend.configure({"config": ensemble_yaml}, [])
    results = by_name(backend.reset())
    assert (results["top"].state, results["top"].ok) == ("ready", True)
    assert results["side"].state == "failed"
    assert results["side"].extra["step"] == "reset"
    assert results["side"].error == "reset broke"
    assert results["front"].state == "missing"

    preflight = by_name(backend.preflight())
    assert preflight["top"].state == "ready"
    assert preflight["side"].error_code == "agent_busy"


def test_partial_start_failure(ensemble_yaml):
    backend = make_backend(fail={"init": {"cam_a"}, "record": {"cam_b"}})
    backend.configure({"config": ensemble_yaml}, [])
    backend.preflight()
    results = by_name(backend.start(TARGET))
    conductor = FakeConductor.instances[0]

    init = next(c for c in conductor.calls if c[0] == "init")
    assert init == (
        "init",
        "sub/beh",
        "beh",
        {"raise_on_failure": False, "agents": list(AGENTS)},
    )
    assert (
        "record",
        {"raise_on_failure": False, "agents": list(AGENTS)},
    ) in conductor.calls

    top, side, front = results["top"], results["side"], results["front"]
    assert (top.state, top.ok, top.extra["step"]) == (
        "failed",
        False,
        "initialize_acquisition",
    )
    assert top.error == "init broke"
    assert top.error_code == "acquisition_failed"
    assert (side.state, side.extra["step"]) == ("failed", "start_recording")
    assert front.state == "recording" and front.ok
    assert front.files == []
    assert front.extra["host"] == "pi-c.example"
    assert front.extra["acquisition_path"] == "sub/beh"
    assert front.extra["acquisition_uuid"]


def test_start_skips_later_steps_when_all_fail_init(ensemble_yaml):
    backend = make_backend(fail={"init": set(AGENTS)})
    backend.configure({"config": ensemble_yaml}, [])
    results = backend.start(TARGET)
    ops = [c[0] for c in FakeConductor.instances[0].calls]
    assert "preview" not in ops
    assert all(r.state == "failed" for r in results)


def test_stop_is_idempotent(ensemble_yaml):
    backend = make_backend(fail={"stop": {"cam_c"}})
    backend.configure({"config": ensemble_yaml}, [])
    backend.preflight()
    backend.start(TARGET)
    first = backend.stop("done")
    second = backend.stop("again")
    conductor = FakeConductor.instances[0]
    assert second is first
    assert [c for c in conductor.calls if c[0] == "stop_acquisition"] == [
        ("stop_acquisition", {"raise_on_failure": False})
    ]
    results = by_name(first)
    assert results["top"].state == "stopped" and results["top"].ok
    assert results["front"].state == "failed"
    assert results["front"].extra["step"] == "stop_acquisition"


def test_stop_before_start_sends_nothing(ensemble_yaml):
    backend = make_backend()
    backend.configure({"config": ensemble_yaml}, [])
    backend.preflight()
    results = backend.stop("aborted")
    assert all(r.state == "stopped" for r in results)
    assert not any(c[0] == "stop_acquisition" for c in FakeConductor.instances[0].calls)


def test_close_swallows_errors_and_is_idempotent(ensemble_yaml):
    backend = make_backend()
    backend.configure({"config": ensemble_yaml}, [])
    backend.preflight()
    backend.close()
    backend.close()
    assert FakeConductor.instances[0].stopped == 1


def test_conductor_error_fails_every_unit(ensemble_yaml):
    def broken(cfg, ens):
        raise OSError("no log dir")

    backend = RceBackend(conductor_factory=broken)
    backend.configure({"config": ensemble_yaml}, [])
    results = backend.preflight()
    assert {r.state for r in results} == {"failed"}
    assert {r.error_code for r in results} == {"conductor_error"}


def test_conductor_console_handler_is_removed(ensemble_yaml):
    root = logging.getLogger()
    level = root.level

    def noisy(cfg, ens):
        root.addHandler(logging.StreamHandler())
        root.setLevel(logging.DEBUG)
        return FakeConductor(cfg, ens)

    before = list(root.handlers)
    backend = RceBackend(conductor_factory=noisy)
    backend.configure({"config": ensemble_yaml}, [])
    backend.preflight()
    assert root.handlers == before
    assert root.level == level


# A camera that is open but records no frame


def test_a_camera_without_frames_fails_at_start(ensemble_yaml, monkeypatch):
    import rpi_camera_ensemble.integrations.msw as msw_mod

    monkeypatch.setattr(msw_mod, "FIRST_FRAME_TIMEOUT_S", 0.2)
    monkeypatch.setattr(msw_mod, "FRAME_POLL_S", 0.05)
    backend = make_backend(
        frames={"cam_b": 0}, camera_errors={"cam_b": "no new frames for 3.0 s"}
    )
    backend.configure({"config": ensemble_yaml}, [])
    backend.preflight()
    by_agent = {r.extra["agent"]: r for r in backend.start(TARGET)}
    assert by_agent["cam_a"].state == "recording"
    failed = by_agent["cam_b"]
    assert failed.state == "failed" and failed.error_code == "no_frames"
    assert "no new frames for 3.0 s" in failed.error
    assert failed.extra["step"] == "first_frame"


def test_a_camera_whose_frames_stopped_fails_at_stop(ensemble_yaml):
    backend = make_backend()
    backend.configure({"config": ensemble_yaml}, [])
    backend.preflight()
    backend.start(TARGET)
    conductor = FakeConductor.instances[0]
    conductor.camera_errors["cam_c"] = "no new frames for 143.7 s"
    by_agent = {r.extra["agent"]: r for r in backend.stop("done")}
    assert by_agent["cam_a"].state == "stopped"
    assert by_agent["cam_c"].state == "failed"
    assert by_agent["cam_c"].error_code == "no_frames"


def test_preflight_fails_an_agent_without_a_camera_model(ensemble_yaml):
    backend = make_backend(camera_models={"cam_a": [], "cam_b": None})
    backend.configure({"config": ensemble_yaml}, [])
    results = by_name(backend.preflight())

    top = results["top"]
    assert (top.state, top.ok, top.error_code) == ("failed", False, "no_camera")
    assert top.extra["step"] == "camera_models"
    assert "no camera sensor" in top.error
    side = results["side"]  # info without capabilities is never ready
    assert (side.state, side.error_code) == ("failed", "no_camera")
    assert results["front"].state == "ready"


def test_preflight_skips_the_camera_model_check_for_the_fake_backend(tmp_path):
    path = tmp_path / "ensemble.yaml"
    agents = {
        "cam_a": {
            "api_url": "http://pi-a.example:8876",
            "camera_config": {"description": "top", "backend": "fake"},
        }
    }
    path.write_text(yaml.safe_dump({"agents": agents}))
    backend = make_backend(camera_models={"cam_a": []})
    backend.configure({"config": str(path)}, [])
    (result,) = backend.preflight()
    assert result.state == "ready", result


SELFTEST = ["acquisition_selftest"]


def test_preflight_runs_the_selftest_where_the_agent_offers_it(ensemble_yaml):
    backend = make_backend(
        features={"cam_a": SELFTEST, "cam_b": SELFTEST},
        fail={"selftest": {"cam_b"}},
    )
    backend.configure({"config": ensemble_yaml}, [])
    results = by_name(backend.preflight())

    top = results["top"]
    assert top.state == "ready" and top.ok
    assert top.extra["selftest_frames"] == 10 and top.extra["selftest_fps"] == 50.0
    side = results["side"]
    assert (side.state, side.ok) == ("failed", False)
    assert side.extra["step"] == "selftest" and "selftest broke" in side.error
    # an older agent without the verb keeps today's checks
    front = results["front"]
    assert front.state == "ready" and "selftest_frames" not in front.extra
    (call,) = [c for c in FakeConductor.instances[-1].calls if c[0] == "selftest"]
    assert call[1] == ["cam_a", "cam_b"]


def test_preflight_selftests_only_ready_agents(ensemble_yaml):
    backend = make_backend(
        features={name: SELFTEST for name in AGENTS},
        busy={"cam_a": {"agent_state": "recording", "running": True}},
        camera_models={"cam_b": []},
    )
    backend.configure({"config": ensemble_yaml}, [])
    results = by_name(backend.preflight())

    assert results["top"].error_code == "agent_busy"
    assert results["side"].error_code == "no_camera"
    assert results["front"].state == "ready"
    (call,) = [c for c in FakeConductor.instances[-1].calls if c[0] == "selftest"]
    assert call[1] == ["cam_c"]


def test_preflight_without_any_selftest_agent_sends_none(ensemble_yaml):
    backend = make_backend()
    backend.configure({"config": ensemble_yaml}, [])
    assert all(r.state == "ready" for r in backend.preflight())
    assert not [c for c in FakeConductor.instances[-1].calls if c[0] == "selftest"]


def test_a_selftest_that_raises_fails_its_units(ensemble_yaml):
    backend = make_backend(features={"cam_a": SELFTEST}, selftest_raises=True)
    backend.configure({"config": ensemble_yaml}, [])
    results = by_name(backend.preflight())

    top = results["top"]
    assert (top.state, top.error_code) == ("failed", "conductor_error")
    assert top.extra["step"] == "selftest" and "event loop gone" in top.error
    assert results["side"].state == "ready"


def test_start_leaves_out_a_unit_that_failed_preflight(ensemble_yaml, monkeypatch):
    import rpi_camera_ensemble.integrations.msw as msw_mod

    # a dead camera fails the selftest: no start command, no first-frame wait
    monkeypatch.setattr(msw_mod, "FIRST_FRAME_TIMEOUT_S", 5.0)
    monkeypatch.setattr(msw_mod, "FRAME_POLL_S", 0.05)
    backend = make_backend(
        features={name: SELFTEST for name in AGENTS},
        fail={"selftest": {"cam_b"}},
        frames={"cam_b": 0},
    )
    backend.configure({"config": ensemble_yaml}, [])
    preflight = by_name(backend.preflight())
    t0 = time.monotonic()
    results = by_name(backend.start(TARGET))
    assert time.monotonic() - t0 < 1.0

    conductor = FakeConductor.instances[-1]
    started = ["cam_a", "cam_c"]
    for op in ("init", "preview", "record"):
        (call,) = [c for c in conductor.calls if c[0] == op]
        assert call[-1]["agents"] == started
    side = results["side"]
    assert side == preflight["side"]
    assert (side.state, side.extra["step"]) == ("failed", "selftest")
    assert results["top"].state == "recording"
    assert results["front"].state == "recording"

    # the stop still reaches every agent
    backend.stop("done")
    stops = [c for c in conductor.calls if c[0] == "stop_acquisition"]
    assert stops == [("stop_acquisition", {"raise_on_failure": False})]


def test_start_without_a_preflight_starts_every_agent(ensemble_yaml):
    backend = make_backend(fail={"selftest": {"cam_b"}}, features={"cam_b": SELFTEST})
    backend.configure({"config": ensemble_yaml}, [])
    backend.preflight()
    backend.close()  # a new conductor: the old preflight no longer holds
    backend.start(TARGET)
    (call,) = [c for c in FakeConductor.instances[-1].calls if c[0] == "init"]
    assert call[-1]["agents"] == list(AGENTS)


def test_start_sends_nothing_when_every_unit_failed_preflight(ensemble_yaml):
    backend = make_backend(
        features={name: SELFTEST for name in AGENTS},
        fail={"selftest": set(AGENTS)},
    )
    backend.configure({"config": ensemble_yaml}, [])
    backend.preflight()
    results = backend.start(TARGET)
    ops = [c[0] for c in FakeConductor.instances[-1].calls]
    assert "init" not in ops and "record" not in ops
    assert all(r.state == "failed" and r.extra["step"] == "selftest" for r in results)
