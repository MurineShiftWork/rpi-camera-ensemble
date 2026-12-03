# Operations

## Deployment

For more than one or two Pis, use the Ansible playbook in
[`deploy/`](https://github.com/MurineShiftWork/rpi-camera-ensemble/tree/main/deploy) from a
control machine with SSH access to the Pis:

```bash
cd deploy/
cp inventory.example.ini inventory.ini   # one line per Pi; rce_version=X.Y.Z per rig
ansible-playbook -i inventory.ini deploy.yaml
```

Per Pi it:

- checks for a 64-bit OS and installs the system packages (`python3-picamera2`,
  `python3-lgpio`, `gpiod`, `rpicam-apps`);
- installs the release named by `rce_version` into its own venv under
  `/opt/rce/releases/<version>`, from the release's hashed requirements file, so nothing is
  resolved at deploy time;
- renders the agent config (hostname as `instance_name`, the GPIO facts under `hardware`)
  and runs the agent as the `rce-agent` systemd service, sandboxed to `data_dir` and the log
  directory;
- sets the boot memory (CMA) for the camera by Pi model;
- refuses to restart an agent that is recording, unless forced;
- checks after the restart that the API answers, the expected version runs, and the camera
  is detected and delivers frames;
- keeps the last three releases, with `rce-release list` / `rce-release use <version>` on the
  Pi for an offline rollback.

The [deploy README](https://github.com/MurineShiftWork/rpi-camera-ensemble/blob/main/deploy/README.md)
covers every setting, the release layout, the service sandbox and the boot config.

A stopped service (restart, reboot) does not lose a recording: the agent receives SIGTERM,
stops the acquisition as a normal stop would (video finalised, timing files saved) and exits.

## API token

The agent requires a bearer token on every command and on `/agent/logs` and `/agent/config`
when one is configured: `api_token` in `agent.yaml`, or the `RCE_API_TOKEN` environment
variable (for example from a root-only environment file of the service, so the token stays
out of shared config files). `/agent/status` and `/agent/info` stay open. An agent without a
token accepts every request and logs a warning at start.

The conductor sends the token from `api_token` in the ensemble YAML or from
`RCE_API_TOKEN`; it is never written to the saved session files. `setup_agents` leaves out
an agent that refuses the token (`error_code` `unauthorized`).

```bash
curl -H "Authorization: Bearer $RCE_API_TOKEN" http://cam01.local:8876/api/v1/agent/config
```

The API is plain HTTP: keep the Pis on a network you control.

## REST API

All routes are under `/api/v1`. Interactive documentation is served by each agent at
`/api/v1/docs` (and `/api/v1/redoc`); the schema is in
[`openapi.json`](https://github.com/MurineShiftWork/rpi-camera-ensemble/blob/main/openapi.json).

| Method | Route | Token | Purpose |
|---|---|---|---|
| GET | `/agent/status` | no | Instance name, uptime, disk usage of the data directory, background threads |
| GET | `/agent/info` | no | Version, API schema version, instance name, capabilities (detected camera sensors, GPIO libraries, features) |
| GET | `/agent/config` | yes | Agent config (token masked) |
| GET | `/agent/logs` | yes | Recent log lines |
| GET | `/agent/acquisition/status` | no | `agent_state`, camera status, frame statistics, `last_session`, `last_selftest` |
| GET | `/agent/acquisition/uuid` | no | UUID of the current acquisition |
| GET | `/agent/acquisition/config` | no | Configs of the current acquisition |
| POST | `/agent/acquisition/init` | yes | Start the acquisition process with a session and camera config |
| POST | `/agent/acquisition/preview` | yes | Start preview (and the MJPEG stream) |
| POST | `/agent/acquisition/record` | yes | Start recording |
| POST | `/agent/acquisition/stop` | yes | Stop and save; takes the session UUID as a guard |
| POST | `/agent/acquisition/reset` | yes | End any acquisition, saving its files, back to `idle` |
| POST | `/agent/acquisition/selftest` | yes | Take a burst of frames without a session |

A failed command answers 409, 422, 503 or 507 with `{"success": false, "error": ...,
"error_code": ...}`; [Failures](concepts.md#failures) lists the codes.

## Monitoring a recording

```python
statuses = conductor.agent_status()          # one request per agent
for s in statuses:
    print(s.agent_name, "ok" if s.ok else f"ERROR: {s.error}")

all_ok = conductor.agent_status_cached()     # from the last heartbeat, no request
acq = conductor.acquisition_status()         # acquisition status per agent
print(acq["cam01"]["agent_state"], acq["cam01"]["debug_info"])
```

`debug_info` carries the measured frame rate, frame count, seconds since the last frame,
the largest frame gap and missed frames, so a stalled camera shows while it records. The
conductor stops every agent once a recording passes its own `max_recording_duration_sec`,
and each agent independently stops at the ensemble's `settings.max_recording_duration_sec`.

## Recovering from a crash

If the process running the conductor is killed mid-session, the agents keep recording
until their duration limit and refuse the next session's init with 409. End what they hold
with a reset, which stops each acquisition first so its files are saved:

```python
with Conductor(ConductorConfig(), EnsembleAcquisitionConfig.from_yaml("ensemble.yaml")) as c:
    c.setup_agents()
    print(c.reset())
```

A Pi that lost power mid-recording leaves `*.partial` timing files next to the video; the
reader loads them and marks the data `recovered` (see
[Timing files during a recording](concepts.md#timing-files-during-a-recording)).

## Logs

The agent logs to `log_dir` on each Pi (and to the journal under systemd:
`journalctl -u rce-agent`). The conductor logs to its `log_dir`, `~/rce_log` by default, one
file per conductor instance.

## One camera without agent or conductor

`rce-acquisition` runs the acquisition directly on a Pi, for bench tests of a camera:

```bash
rce-acquisition run --camera-config camera.yaml --name test --output-dir /data/test \
    --duration 10
```

`camera.yaml` holds one `camera_config` (see [Configuration](configuration.md)); the files
are the same as from an agent, with `standalone` (or `--instance-name`) as the component.
