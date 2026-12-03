# Getting started

This page takes you from nothing to a first recording with one or more cameras. For a Pi
that has never had a camera attached, start with
[Prepare a Raspberry Pi](tutorial/raspberry_pi.md). For many Pis, the
[Ansible deployment](operations.md#deployment) does all of the Pi-side steps below.

## Requirements

- Raspberry Pi 4 or 5 with a CSI camera, 64-bit Raspberry Pi OS (Bookworm or Trixie).
- An acquisition machine (Linux, macOS or Windows) that reaches every Pi over the network.
- Python 3.11 or later on both.

## Install on each Raspberry Pi (agent)

`picamera2` is built against the system's `libcamera` and numpy and cannot be installed
reliably with pip, so it comes from apt and the virtual environment sees the system
packages:

```bash
sudo apt install -y python3-picamera2 python3-lgpio gpiod rpicam-apps
python3 -m venv --system-site-packages ~/rce-venv
~/rce-venv/bin/pip install "rpi-camera-ensemble[agent,lgpio]"
```

`gpiod` provides `gpiodetect`, which the agent uses to find the GPIO header chip by its
label when it starts. Check the camera with `rpicam-hello --list-cameras` before going on.

## Install on the acquisition machine (conductor)

```bash
pip install "rpi-camera-ensemble[conductor]"
```

## Configure and start an agent

Write a template with every field at its default, then edit it:

```bash
rce-agent config --to-template agent.yaml
```

The fields that matter first:

```yaml
instance_name: cam01        # unique in the ensemble; part of every file name
api_host: 0.0.0.0
api_port: 8876
api_token: null             # set one, or export RCE_API_TOKEN (see Operations)
data_dir: /data             # recordings go below this directory
log_dir: /home/pi/rce_log
hardware:
  gpiochip: auto            # find the header GPIO chip by label
  ttl_library: lgpio
  ttl_out_pin: 25           # BCM GPIO numbers; null disables the line
  ttl_in_pin: 23
```

Check it and start the agent:

```bash
rce-agent config --validate agent.yaml
rce-agent run --config agent.yaml
```

From the acquisition machine, the agent should now answer:

```bash
curl http://cam01.local:8876/api/v1/agent/info
```

The interactive API documentation is at `http://cam01.local:8876/api/v1/docs`.

## Describe the ensemble

The ensemble config lives on the acquisition machine and lists every agent and its camera
settings. `rce-conductor config --to-template ensemble.yaml` writes a full template; a
minimal one for two cameras:

```yaml
schema_version: 1
settings:
  max_recording_duration_sec: 3600     # each agent stops itself after this
agents:
  cam01:
    api_url: http://cam01.local:8876
    camera_config:
      picamera2:
        resolution: [1280, 960]
        framerate: 30
  cam02:
    api_url: http://cam02.local:8876
    camera_config:
      picamera2:
        resolution: [1280, 960]
        framerate: 30
```

Everything not set takes its default; [Configuration](configuration.md) lists all fields.
The TTL pins come from each agent's `hardware` section unless an entry overrides them.
Check the file with `rce-conductor config --validate ensemble.yaml`.

## Check the cameras

```bash
rce-conductor selftest --config ensemble.yaml
```

Each camera takes a burst of frames without recording, writing files or pulsing the sync
line, and the command prints one line per agent:

```
cam01: ok (10/10 frames, 29.9 fps)
cam02: ok (10/10 frames, 30 fps)
```

It exits with status 1 if any camera failed.

## Record

From the shell, a 60-second recording (omit `--duration` to record until Ctrl+C):

```bash
rce-conductor run --config ensemble.yaml \
    --acquisition-path experiment_001 --acquisition-name session_01 --duration 60
```

The same from Python:

```python
from rpi_camera_ensemble.conductor.conductor import Conductor
from rpi_camera_ensemble.config.acquisition import EnsembleAcquisitionConfig
from rpi_camera_ensemble.config.conductor import ConductorConfig

ensemble_cfg = EnsembleAcquisitionConfig.from_yaml("ensemble.yaml")
conductor_cfg = ConductorConfig(data_dir="/data/conductor")   # keeps a copy of the configs

with Conductor(config=conductor_cfg, ensemble_config=ensemble_cfg) as conductor:
    conductor.setup_agents()                 # checks every agent; leaves out failures
    conductor.initialize_acquisition(
        acquisition_path="experiment_001",   # relative to each agent's data_dir
        acquisition_name="session_01",       # first part of every file name
    )
    conductor.start_preview()                # auto exposure settles (2 s minimum)
    conductor.start_recording()
    input("Recording. Press Enter to stop.")
    conductor.stop_acquisition()
# leaving the block stops the conductor (and the session, if no stop was sent)
```

Every command raises `EnsembleError` if it failed on any agent; pass
`raise_on_failure=False` to get the per-agent results instead (see
[Failures](concepts.md#failures)).

## Find the files

Each Pi writes its files under `data_dir/acquisition_path`:

```
/data/experiment_001/
  session_01.rce.cam01.20260101120000.video.h264
  session_01.rce.cam01.20260101120000.ttl_out.npz
  session_01.rce.cam01.20260101120000.ttl_in.npz
  session_01.rce.cam01.20260101120000.debug_acq_meta.yaml
  session_01.rce.cam01.20260101120000.debug_ttl_tx.npz
```

[Output files](concepts.md#output-files) says what each one holds.

The videos stay on the Pis; copy them to where you analyse them, for example with
`rsync -a pi@cam01.local:/data/experiment_001/ experiment_001/`. With `data_dir` set in
`ConductorConfig`, the conductor writes its own config and the full ensemble config with the
session UUID to `data_dir/acquisition_path` on the acquisition machine. `rce-conductor run`
does not set it, so it keeps only its log.

[Read and align a session](tutorial/session_reader.md) shows how to load and check the
result.
