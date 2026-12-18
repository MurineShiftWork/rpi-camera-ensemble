# Concepts

## Agent and Conductor model

RPi Camera Ensemble is built around two roles: the **Conductor** and the **Agent**.

The **Agent** (`rpi_camera_ensemble.agent.Agent`) runs on each Raspberry Pi. It starts
a FastAPI HTTP server and owns the local camera acquisition process. The agent is
normally launched via the `rce-agent run` CLI command. Each agent is identified by a
unique `instance_name` (e.g. `rpi-01`) which appears in all output filenames.

The **Conductor** (`rpi_camera_ensemble.conductor.Conductor`) runs on a central
acquisition machine (not on the RPis). It holds an `AgentClient` for each configured
RPi, keeps a background asyncio event loop running in a daemon thread, and dispatches
HTTP commands concurrently to all agents. Commands are fired with `asyncio.gather` so
the network round-trip to each RPi happens in parallel rather than sequentially.

The conductor is configured via `ConductorConfig` (timeouts, heartbeat, log directory)
and the ensemble via `EnsembleAcquisitionConfig` (one `AgentAcquisitionConfig` entry
per RPi, each specifying the agent URL and camera settings). The `AgentClient` owns
the `/api/v1` prefix: `api_url` may be `http(s)://host:port` with or without it.

Each HTTP request has its own timeout, set above what the agent itself allows for that
call, so the conductor does not give up while a Pi is still working:

| `ConductorConfig` field | Default | Agent budget |
|---|---|---|
| `request_timeout` (status, preview, record) | 15 s | 10 s per command |
| `init_timeout` | 60 s | 30 s camera init and warmup, plus process teardown on failure (15 s, then 2 s each after SIGTERM and SIGKILL) |
| `stop_timeout` | 45 s | 20 s stop and save, plus the same process teardown |

## Session lifecycle

A typical recording session follows four steps:

1. **`Conductor.start()`** - starts the background event loop and HTTP session. If
   you use the conductor as a context manager this is called automatically on
   `__enter__`.

2. **`Conductor.setup_agents()`** - reads `EnsembleAcquisitionConfig.agents`, creates
   an `AgentClient` for each entry and checks every agent concurrently: it must answer
   its status endpoint, and `GET /agent/info` must report the conductor's
   `api_schema_version` and, if the ensemble entry sets `instance_name`, that name.
   An agent that fails is left out, its result naming why (`error_code`
   `unreachable`, `incompatible_agent` or `wrong_agent`); `EnsembleError` is raised
   unless `raise_on_failure=False`. Each accepted agent gets its own heartbeat task
   (every `heartbeat_interval` seconds, if `enable_heartbeat`).

3. **`Conductor.initialize_acquisition(acquisition_path, acquisition_name)`** - calls
   `EnsembleAcquisitionConfig.initialize_session()` to attach a fresh UUID and
   start timestamp, serializes per-agent YAML configs to `data_dir`, then POSTs the
   per-agent `AgentAcquisitionRequest` payload to every agent concurrently. Agents
   configure their camera and output paths at this point but do not yet record.
   `acquisition_path` is relative to each agent's `data_dir` and uses `/` (no
   absolute path, no Windows drive or backslash, no `..`) and `acquisition_name` has no path separator; an agent refuses anything
   that would resolve outside `data_dir` with 422 and `error_code`
   `invalid_request`.
   A session that is still init-only (no recording started, no stop attempted) with
   the same path and name is kept, so a retry after a partial init keeps one UUID;
   an agent that already holds that UUID answers the repeated init with success and
   leaves its acquisition as it is, while an init with another UUID is refused.

4. **`Conductor.start_recording()`** - signals every agent to begin video capture and
   TTL emission simultaneously.
   The `max_recording_duration_sec` limit counts from here, once per recording
   (preview time does not count); when it is exceeded the conductor stops all agents.

To end a session call **`Conductor.stop_acquisition()`**, which sends the session UUID
to every agent as a guard against stale stop requests. A stop right after init (no
preview or recording) is a success: the acquisition process saves its TTL files and
exits. `Conductor.stop()` (or `__exit__`) stops the session only if no stop was sent
for it yet, then cancels background tasks, closes the shared HTTP session, joins
the background thread and closes its event loop. A second `stop()` does nothing.

The `start_preview()` method is available between `initialize_acquisition` and
`start_recording` to let the camera auto-exposure algorithm settle before recording
begins.

## Agent state

`GET /agent/acquisition/status` answers from the latest status the acquisition
process published (every 0.5 s and with each command reply), so it never waits on a
busy process; `heartbeat_age_s` is that status's age, and one older than 5 s is
reported as not responding. It also carries:

- `agent_state`: `idle`, `initializing`, `ready`, `previewing`, `recording`,
  `stopping` or `failed`. The agent stores no state of its own: it derives this on
  each read from whether the acquisition process exists and is alive, the command in
  flight (init, stop) and the camera phase (`status`) the process publishes in every
  heartbeat. `failed` means the process died, did not exit after a stop and may
  still hold the camera, or its camera is in `error` (also mid-recording); a new
  init is refused until a reset.
- `last_session`: UUID, name, start and end of the latest acquisition, kept after its
  process has gone, with `result` (`stopped`, `max_duration`, `failed`, `died` or
  `reset`), `reason` (what ended it: `stop`, `max_duration`, `reset`, `shutdown`,
  `init` or `died`) and `saved` (whether the stop that ended it saved the files). A
  recording whose camera delivered no frame ends `failed` (`no_frames`) with
  `saved: true`; a reset records in `saved` whether its stop saved anything.

The agent stops a recording itself once it has run for
`settings.max_recording_duration_sec` (default 3 h), on its own clock, and records
the result `max_duration`; the limit holds when the host crashed or lost the network.

A stop is idempotent per session: a stop for the UUID of the latest session after it
ended (at its duration limit, by an earlier or concurrent stop, by a reset or on a
signal) gets the reply that ended it, 200 when its files were saved, and changes
nothing. Every state change of the agent (init, preview, record, stop, reset, the
duration stop and the stop on a signal) holds one lock, so two of them never
interleave; status reads never wait on it.

`POST /agent/acquisition/reset` (token required) ends any acquisition whatever its
UUID, sending it a stop first so its files are saved, and returns the agent to
`idle`. It fails (503) only when the process is still alive after SIGKILL.
`Conductor.reset()` sends it to every agent; it is the way out when a host process
was killed mid-session: its agents keep recording (until their own duration limit)
and refuse the next session's init with 409.

### Camera selftest

`POST /agent/acquisition/selftest` (token required) checks that the camera delivers
frames without starting a session. The agent starts an acquisition process in selftest
mode, the same process and transition lock as a session: it opens the camera with the
`camera_config` of the request (TTL pins forced off), takes `frames` frames (2 to 200,
default 10) from the running camera within `timeout_s` (at most 10 s, default 3 s),
releases the camera and exits. No encoder runs and the TTL callback is never set, so
nothing is written under the data root and no pulse reaches the sync line while other
devices may be recording.

The burst fails when fewer frames arrive (`no_frames`), a frame has no sensor
timestamp, the timestamps do not increase, a frame buffer is empty, or the measured
rate is below half the configured frame rate (`acquisition_failed`); any exception,
also from the process or its manager, is a failed result, never a pass. A pass replies
200, a failure 503, both with the result (`frames`, `fps_measured`, `fps_expected`,
`frame_bytes_min`, `reason`). The result is kept as `last_selftest` in the acquisition
status; `last_session` is left as it was. While any acquisition process exists (a
session, or a failed one awaiting a reset) the selftest is refused with 409
(`wrong_state`) and records nothing.

Agents that serve it list `acquisition_selftest` in `capabilities.features` of
`/agent/info`. `Conductor.selftest()` runs it on every set-up agent concurrently, each
with its ensemble camera config, and returns an `EnsembleResult` whose
`body["selftest"]` holds each result; an agent without the feature fails with
`selftest_unsupported` without a request. `rce-conductor selftest --config
ensemble.yaml` prints one line per agent and exits 1 if any failed.

## Failures

The agent answers a failed acquisition command with a non-2xx status and the same body
as a success, `{"success": false, "error": "..."}`. Every failure inside the agent
carries an `error_code` (from the acquisition process or its manager), and the status
is chosen from that code alone, so rewording an error message never changes it:

| Status | `error_code` | Meaning |
|---|---|---|
| 409 | `wrong_state`, `uuid_mismatch` | Wrong state (no acquisition, one already running) or `acquisition_uuid` mismatch |
| 422 | `invalid_request` | Invalid request or acquisition config |
| 503 | `acquisition_failed` | Camera or hardware failure, or the acquisition process died or is not responding |
| 503 | `no_frames` | A stop that saved the files of a recording without a single frame |
| 507 | `insufficient_storage` | Not enough storage for `max_recording_duration_sec` |

A stop whose UUID is not the running acquisition's is refused with 409 before it
reaches the acquisition, which keeps recording.

`AgentClient` reads the reply into an `AgentResult` (`success`, `status_code`,
`error`; `status_code` is None when the agent could not be reached). A command counts
as successful only with a 2xx status and `success: true`, so an older agent that
answers failures with 200 is still reported as failed.

`initialize_acquisition`, `start_preview`, `start_recording`, `stop_acquisition` and
`reset` (and `selftest`) return an `EnsembleResult`, a dict of `AgentResult` by agent name with `failed`,
`succeeded` and `ok`. If any agent failed they raise `EnsembleError`, whose `results`
and `failed` name every agent's outcome. Pass `raise_on_failure=False` to get the
results instead and decide whether to continue without the failed agents. The
`rce-conductor run` command exits with status 1 when any agent failed.

## Timing files during a recording

The frame timestamps (`ttl_out`) and TTL-in edges (`ttl_in`) are held in memory and
saved as npz files when the acquisition stops. So that a killed process or a power
loss does not lose them, a background thread in the acquisition process appends the
rows recorded since its last pass to `*.ttl_out.partial` and `*.ttl_in.partial` every
60 s: one append and fsync per file and minute, never a write from the camera's frame
callback, so a slow SD card delays only that thread. After a clean stop the partial
files are removed. One left behind means the recording did not stop cleanly: the
reader then loads that slot from it and marks it `recovered`, and validation warns
that up to the last minute may be missing. Format: raw int64 rows, `(sensor_ts,
monotonic_ts)` and `(kernel_ts, monotonic_ts, level, realtime_ns)`.

## Fake camera

`camera_config.backend: fake` replaces the sensor with a timer at
`picamera2.framerate`. Everything else is the real code: the agent API, the
acquisition process and the conductor. Each recorded frame calls
the TTL-out callback and adds a row to the `ttl_out` timestamps (`sensor_ts` is the
monotonic time of the tick). The video file holds one line per frame, not a video.
It is how the end-to-end tests run the whole system on a machine without camera or GPIO
(with `out_pin: null` and `in_pin: null`), and a way to try a conductor setup before the
cameras arrive:

```yaml
camera_config:
  backend: fake
  picamera2: {framerate: 30}
  ttl: {out_pin: null, in_pin: null}
```

## TTL sync backends

Each agent can emit hardware TTL pulses to synchronise the camera frame timestamps
with external recording systems. Two GPIO backends are supported:

- **lgpio** (`LgpioTTLEmitter`) uses the Linux GPIO character device through the
  `lgpio` library. Works on Pi 4 and Pi 5, no daemon. The default.
- **pigpio** (`PigpioTTLEmitter`) uses the `pigpiod` daemon with pre-built waveforms.
  Legacy: unmaintained, not packaged for current Raspberry Pi OS and not working on a Pi 5.

The library is `hardware.ttl_library` in the agent config, or `camera_config.ttl.library`
in the ensemble to override it for a session. The `TTLEmitter` factory returns the
implementation and raises `ImportError` if that library is not installed.

## Output files

Every file of a run follows one pattern, built and parsed by `rpi_camera_ensemble.naming`:

```
{basename}.rce.{component}.{timestamp}.{filetype}
```

`basename` is the acquisition name (opaque; it may contain dots). `component` is
`conductor` or the agent's `instance_name`. `timestamp` is the session start time
(`YYYYmmddHHMMSS`), the same in every file of one run on every machine, so it tells runs
apart: if an acquisition is restarted into the same directory, the reader takes the latest
run (with a warning) and `run="YYYYmmddHHMMSS"` selects another.

Each agent writes, under `data_dir/acquisition_path`:

| File type | Written when | Contents |
|---|---|---|
| `video.h264` | always | Raw H.264 stream (no container; see the tutorial for conversion). |
| `ttl_out.npz` | encoder `h264_ttl` | One row per encoded frame: `sensor_ts` (int64 ns, the sensor's frame timestamp) and `monotonic_ts` (int64 ns, the Pi's `CLOCK_MONOTONIC` in the frame callback). |
| `ttl_in.npz` | `in_pin` set | One row per edge on the input pin: `timestamp` (float64 s, wall clock), `data` (level). Current files add `kernel_ts` (edge time from the GPIO driver, unit in `kernel_ts_unit`), `monotonic_ts` (int64 ns) and `anchor_start` / `anchor_stop` (realtime, monotonic and boottime ns read together at start and stop). |
| `debug_ttl_tx.npz` | `out_pin` set | The emitter's own event log, for diagnosing pulse timing. |
| `debug_acq_meta.yaml` | after warmup, rewritten at cleanup | Each control's range and default (`camera_controls`), the image settings in use when recording started (`frozen_controls.frame`: exposure, gains, lux) and the values held for the recording (`frozen_controls.applied`), the full configs and the status. |
| `ttl_out.partial`, `ttl_in.partial` | during a recording | Minute-by-minute checkpoints, removed after a clean stop (see [Timing files during a recording](#timing-files-during-a-recording)). |

With `ConductorConfig.data_dir` set, the conductor writes `ensemble.yaml` (the ensemble
config with the session UUID and start time) and `cfg.yaml` (its own config) under
`data_dir/acquisition_path` on the acquisition machine. Copy the agent files next to them
to read the whole session in one place.

`kernel_ts` from pigpio is the daemon's 32-bit microsecond tick, stored as received: it
wraps about every 72 minutes, so use `monotonic_ts` for long recordings.
