# Getting Started

## Installation

### On the acquisition machine (Conductor)

The Conductor runs on any machine that can reach the Raspberry Pis over the network.
Only the `conductor` extra is required:

```bash
pip install "rpi-camera-ensemble[conductor]"
```

### On each Raspberry Pi (Agent)

Install the `agent` and `lgpio` extras.
`lgpio` is the recommended GPIO library for both RPi 4 and RPi 5:

```bash
pip install "rpi-camera-ensemble[agent,lgpio]"
```

`picamera2` must be installed as a system package on the Pi because it depends on
`libcamera` and cannot be installed via pip alone:

```bash
sudo apt install -y python3-picamera2 gpiod
```

> **RPi 5 note:** the GPIO subsystem changed in RPi 5. Use `lgpio` (not `pigpio`). The agent
> finds the header GPIO chip by label (`pinctrl-rp1`) when it starts.

### Install from source

```bash
git clone https://github.com/MurineShiftWork/rpi-camera-ensemble.git
cd rpi-camera-ensemble
pip install -e ".[agent,lgpio,conductor,dev]"
```

---

## Network prerequisites

The Conductor communicates with each Agent over HTTP. Before starting:

1. All Raspberry Pis must be reachable from the acquisition machine on the
   configured port (default: **8876**).
2. Assign static IP addresses to each Pi (via your router or `/etc/dhcpcd.conf`).
3. Confirm reachability with a quick ping or `curl`:

```bash
curl http://192.168.1.10:8876/api/v1/agent/status
```

---

## Setting up an Agent on each Raspberry Pi

### Create an agent config file

Generate a template with default values:

```bash
rce-agent config --to-template agent.yaml
```

Edit the key fields:

```yaml
instance_name: rpi-01       # unique name across the ensemble
api_host: 0.0.0.0
api_port: 8876
data_dir: /data/recordings
log_dir: /data/logs
```

### Validate the config

```bash
rce-agent config --validate agent.yaml
```

### Start the agent

```bash
rce-agent run --config agent.yaml
```

The agent starts a FastAPI server and waits for instructions from the Conductor.
For unattended deployment, run it as a systemd service (see `deploy/`).

---

## Creating an Ensemble config on the Conductor

The ensemble config (`ensemble.yaml`) lists every agent and its camera settings.
Generate a minimal template:

```bash
rce-conductor config --to-template ensemble.yaml
```

A minimal ensemble with two cameras:

```yaml
settings:
  max_recording_duration_sec: 10800.0   # 3 hours hard limit

agents:
  rpi-01:
    api_url: http://192.168.1.10:8876
    camera_config:
      ttl:
        # library, gpiochip, out_pin and in_pin come from the agent config
        # (hardware:); set one here only to override it for this session
        out_duration_us: 1000

  rpi-02:
    api_url: http://192.168.1.11:8876
    camera_config:
      ttl:
        out_pin: 24        # override: BCM GPIO number
        out_duration_us: 1000
```

---

## Starting and stopping acquisition

### Python API

```python
from rpi_camera_ensemble.conductor.conductor import Conductor
from rpi_camera_ensemble.config.acquisition import EnsembleAcquisitionConfig
from rpi_camera_ensemble.config.conductor import ConductorConfig

ensemble_cfg = EnsembleAcquisitionConfig.from_yaml("ensemble.yaml")
conductor_cfg = ConductorConfig(log_dir="/data/logs/conductor")

with Conductor(config=conductor_cfg, ensemble_config=ensemble_cfg) as conductor:
    conductor.setup_agents()   # verify all agents are reachable

    conductor.initialize_acquisition(
        acquisition_path="experiment_001",
        acquisition_name="session_01",
    )

    conductor.start_preview()    # let auto-exposure settle (~2 s warmup)
    conductor.start_recording()  # begin recording on all cameras

    input("Press Enter to stop...")

    conductor.stop_acquisition()
# context manager calls conductor.stop() on exit
```

### CLI

Run a timed 60-second acquisition:

```bash
rce-conductor run \
    --config ensemble.yaml \
    --acquisition-path experiment_001 \
    --acquisition-name session_01 \
    --duration 60
```

Run until Ctrl+C:

```bash
rce-conductor run \
    --config ensemble.yaml \
    --acquisition-path experiment_001 \
    --acquisition-name session_01
```

Skip the preview warmup (useful for fast iteration during testing):

```bash
rce-conductor run --config ensemble.yaml \
    --acquisition-path test --acquisition-name quick \
    --no-preview --duration 5
```
