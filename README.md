[![PyPI](https://img.shields.io/pypi/v/rpi-camera-ensemble)](https://pypi.org/project/rpi-camera-ensemble/) [![Docs](https://img.shields.io/badge/docs-github.io-blue)](https://murineshiftwork.github.io/rpi-camera-ensemble/)

# RPi Camera Ensemble

Central orchestration of synchronized video acquisition across multiple Raspberry Pi cameras.

**Documentation:** https://murineshiftwork.github.io/rpi-camera-ensemble/

Runs a **Conductor** on the acquisition machine that controls one or more **Agents**: each Agent is a FastAPI server running on an individual Raspberry Pi, managing local camera acquisition and GPIO-based TTL synchronization.

---

## Features

- **Multi-camera orchestration**: start/stop all cameras with a single call; UUID-guarded sessions prevent accidental stops
- **TTL synchronization**: per-frame GPIO pulses (emitter) and edge-detection timestamps (receiver) via `lgpio` (RPi 4 + RPi 5) or legacy `pigpio`
- **PiCamera2 backend**: uses the modern `libcamera` stack; preview and recording states
- **REST API on each agent** under `/api/v1`: `GET /agent/status`, `GET /agent/info` (version, API schema version, instance name, capabilities), `POST /agent/acquisition/init`, `/preview`, `/record`, `/stop`; a failed command answers 409 (wrong state or UUID), 422 (invalid config), 503 (camera or process failure) or 507 (storage) with `{"success": false, "error": ...}`
- **Heartbeat monitoring**: one background health check per agent, started by `setup_agents()`, with configurable interval
- **Disk space check**: pre-acquisition guard based on estimated bitrate and free space
- **Camera checks**: detected sensors listed without opening the camera; a selftest takes a burst of frames from every camera without recording
- **Crash safety**: each agent stops at its own duration limit; timestamps are checkpointed to disk every minute; a reset recovers agents left by a killed controller
- **Session reader**: `RCESession` loads a recorded session, `validate_session` reports frame counts, frame rate, jitter and dropped frames
- **CLI**: `rce-agent run/config`, `rce-conductor run/selftest/config`, `rce-acquisition run` (one camera, no agent)
- **Deployment**: Ansible playbook with hashed, pinned releases, a sandboxed systemd service, post-install camera check and offline rollback

---

## Architecture

```
Conductor (acquisition machine)
    │  HTTP via aiohttp
    ├── AgentClient → Agent (RPi cam01)  →  Acquisition → PiCamera2
    ├── AgentClient → Agent (RPi cam02)  →  Acquisition → PiCamera2
    └── AgentClient → Agent (RPi cam03)  →  Acquisition → PiCamera2
                                                    │
                                              TTL out pin (lgpio)
                                              TTL in  pin (lgpio)
```

---

## Requirements

- Python ≥ 3.11
- **On each Raspberry Pi** (Pi 4 or 5, 64-bit Raspberry Pi OS): `python3-picamera2`, `python3-lgpio` and `gpiod` from apt (`gpiodetect` finds the GPIO chip), in a venv created with `--system-site-packages`
- **On the acquisition machine (Conductor)**: `aiohttp`

---

## Installation

```bash
# Acquisition machine (Conductor only)
pip install "rpi-camera-ensemble[conductor]"

# On each Raspberry Pi (Agent + TTL sync)
sudo apt install -y python3-picamera2 python3-lgpio gpiod rpicam-apps
python3 -m venv --system-site-packages ~/rce-venv
~/rce-venv/bin/pip install "rpi-camera-ensemble[agent,lgpio]"
```

Install from source:

```bash
git clone https://github.com/MurineShiftWork/rpi-camera-ensemble.git
cd rpi-camera-ensemble
pip install -e ".[agent,lgpio,dev]"
```

---

## Quick start

### Agent (on each Raspberry Pi)

Create a config file (`agent.yaml`):

```yaml
instance_name: cam01
api_host: 0.0.0.0
api_port: 8876
data_dir: /data/recordings
log_dir: /data/logs
```

Start the agent:

```bash
rce-agent run --config agent.yaml
```

Generate a template config:

```bash
rce-agent config --to-template agent.template.yaml
```

### Conductor (on the acquisition machine)

```python
from rpi_camera_ensemble.conductor.conductor import Conductor
from rpi_camera_ensemble.config.acquisition import EnsembleAcquisitionConfig
from rpi_camera_ensemble.config.conductor import ConductorConfig

ensemble_cfg = EnsembleAcquisitionConfig.from_yaml("ensemble.yaml")
conductor_cfg = ConductorConfig(log_dir="/data/logs/conductor")

with Conductor(config=conductor_cfg, ensemble_config=ensemble_cfg) as conductor:
    conductor.setup_agents()
    conductor.initialize_acquisition(
        acquisition_path="recordings/experiment_001",  # under each agent's data_dir
        acquisition_name="experiment_001",
    )
    conductor.start_preview()
    conductor.start_recording()
    # ... recording ...
    conductor.stop_acquisition()
```

Ensemble config (`ensemble.yaml`). `api_url` is the agent's address; the client adds
the `/api/v1` prefix (`http://host:port/api/v1` and the older `http://host:port//api/v1`
also work):

```yaml
schema_version: 1
agents:
  cam01:
    api_url: http://cam01.local:8876
    camera_config: {}
  cam02:
    api_url: http://cam02.local:8876
    camera_config: {}
```

---

## API token

The agent requires a bearer token on every command and on `/agent/logs` and
`/agent/config` when one is configured: `api_token` in `agent.yaml`, or the
`RCE_API_TOKEN` environment variable (for example from a root-only environment file
of the service). `/agent/status` and `/agent/info` stay open. An agent without a
token accepts every request and logs a warning at start.

The conductor sends the token from `api_token` in the ensemble YAML or from
`RCE_API_TOKEN`; it is never written to the saved session YAML. `setup_agents`
leaves out an agent that refuses the token (`error_code` `unauthorized`).

```bash
curl -H "Authorization: Bearer $RCE_API_TOKEN" http://cam01.local:8876/api/v1/agent/config
```

---

## TTL synchronization

The GPIO facts of each Pi (TTL library, GPIO chip, pins, sensor mode) live in its agent
config under `hardware`, rendered by the deploy (defaults in
`deploy/roles/rce_defaults/defaults/main.yaml`, set per rig or host in the inventory). The agent finds the header GPIO chip by label when it starts (`pinctrl-rp1` on a
Pi 5, `pinctrl-bcm2711` / `pinctrl-bcm2835` on earlier models), because its number depends on
the kernel. `camera_config.ttl` in `ensemble.yaml` leaves these fields at `agent` and
overrides one only when it sets it. Pins are BCM GPIO numbers (0 to 27):

```yaml
agents:
  cam01:
    api_url: http://192.0.2.10:8876
    camera_config:
      ttl:
        out_duration_us: 1000
        # optional overrides of the agent's hardware settings:
        # library: lgpio
        # gpiochip: pinctrl-rp1  # a label, or a number for /dev/gpiochipN
        # out_pin: 25            # emits a pulse on each encoded frame; null disables
        # in_pin: 23             # records edges from an external trigger; null disables
```

`lgpio` uses the GPIO character device directly, without a daemon. The agent resolves
`gpiochip: auto` or a chip label with `gpiodetect` from the `gpiod` package.

> **RPi 5 note**: leave `gpiochip` to the agent; RP1 is gpiochip4 on early Pi 5 kernels and
> gpiochip0 on current ones. `gpiodetect` on the Pi lists the chips.

---

## Output structure

Each agent writes files named `{basename}.rce.{instance}.{timestamp}.{type}`, with the
session start as `YYYYmmddHHMMSS`, under `data_dir/acquisition_path` on its Pi:

```
/data/recordings/experiment_001/
├── experiment_001.rce.cam01.20260101120000.video.h264
├── experiment_001.rce.cam01.20260101120000.ttl_out.npz
├── experiment_001.rce.cam01.20260101120000.ttl_in.npz
├── experiment_001.rce.cam02.20260101120000.video.h264
├── experiment_001.rce.cam02.20260101120000.ttl_out.npz
└── experiment_001.rce.cam02.20260101120000.ttl_in.npz
```

`ttl_out` holds the sensor and monotonic timestamp of every frame, `ttl_in` the edges on the
input pin. Copy the files from the Pis into one directory to read them.

Load and validate a session from the acquisition machine:

```python
from rpi_camera_ensemble.io import RCESession, validate_session

session = RCESession.from_directory("/data/recordings/experiment_001/")
qc = validate_session(session)
qc.print_report()
```

---

## Deployment

See [`deploy/`](https://github.com/MurineShiftWork/rpi-camera-ensemble/tree/main/deploy) for the Ansible playbook that provisions the Pis (apt packages, a pinned release in its own venv, the systemd service, boot memory, post-install camera check), and [Operations](https://murineshiftwork.github.io/rpi-camera-ensemble/operations/) in the docs.

---

## Development

```bash
uv sync --extra dev
uv run pre-commit install
uv run pytest
```

---

## License

BSD-3-Clause-NonCommercial: free to use, modify and redistribute for non-commercial research,
academic and educational purposes under the BSD 3-clause conditions. Commercial use, including
sale, paid licensing or paid services built on it, needs a separate commercial licence. Copyright
(c) 2025-present Lars B. Rollik. Full terms in [LICENSE](LICENSE).
