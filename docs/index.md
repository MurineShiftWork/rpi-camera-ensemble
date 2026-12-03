# RPi Camera Ensemble

Synchronised video acquisition across many Raspberry Pi cameras, controlled from one machine.

RPi Camera Ensemble (RCE) turns a set of Raspberry Pis with cameras into one recording
system. A small HTTP server, the **agent**, runs on each Pi and owns its camera. A
**conductor** on your acquisition machine starts, monitors and stops all of them together,
and every frame of every camera is timestamped and can be tied to an external clock
through TTL pulses on the Pi's GPIO header.

It runs on current Raspberry Pi OS (Bookworm and Trixie) on Pi 4 and Pi 5, uses the
`libcamera` / `picamera2` camera stack, and installs from PyPI.

## What it does

- **One command for all cameras.** `initialize`, `preview`, `record` and `stop` go to every
  agent concurrently; each command returns one result per camera, so a failed camera is
  named instead of hidden.
- **Frame timing you can align.** For every encoded frame the agent stores the sensor
  timestamp and the Pi's monotonic time, and emits a TTL pulse on a GPIO pin. Edges from an
  external trigger on an input pin are recorded on the same clock. Another recording system
  that logs the pulses can be aligned frame by frame.
- **Safe sessions.** Each session has a UUID; a stop for another session is refused, a stop is
  idempotent, and an agent ends a recording on its own at the duration limit even if the
  acquisition machine crashes or loses the network.
- **Checks before you record.** The agent reports which camera sensors it detects without
  opening them, and a selftest takes a burst of frames from each camera without writing
  anything or pulsing the sync line. A disk-space check refuses a session that would not fit.
- **Recovery.** Timestamps are appended to disk every minute during a recording, so a power
  loss costs at most the last minute of timing data. A reset ends a session left behind by a
  killed controller and saves its files.
- **Readable output.** One naming scheme for every file; a reader loads a session directory
  into Python objects and a quality check reports frame counts, effective frame rate, jitter
  and dropped frames per camera.
- **Fleet deployment.** An Ansible playbook installs a pinned release with hashed
  dependencies on every Pi, runs the agent as a sandboxed systemd service, checks each camera
  after the install and keeps earlier releases for an offline rollback.

## How it fits together

```
Acquisition machine                          Raspberry Pi (one per camera)
-------------------                          -----------------------------
rce-conductor / Conductor (Python)           rce-agent: HTTP API on port 8876
  ensemble.yaml: agents, camera settings       agent.yaml: name, dirs, token, GPIO pins
        |                                            |
        |  HTTP /api/v1 (bearer token)               v
        +------------------------------------->  acquisition process
                                                   picamera2 -> H.264 video
                                                   frame callback -> TTL out pulse
                                                   GPIO edges <- TTL in
                                                   files under data_dir
```

| Component | Runs on | Entry point | Purpose |
|---|---|---|---|
| Agent | each Pi | `rce-agent run` | REST API, one acquisition process at a time |
| Acquisition process | each Pi | started by the agent | camera, encoder, TTL out/in, file writing |
| Conductor | acquisition machine | `rce-conductor run`, `Conductor` class | drives all agents as one session |
| Session reader | anywhere | `RCESession`, `validate_session` | loads and checks recorded files |
| Standalone acquisition | a Pi | `rce-acquisition run` | one camera without agent or conductor |
| Deploy | control machine | `deploy/deploy.yaml` (Ansible) | installs and configures the Pis |

## A session in four lines

```python
from rpi_camera_ensemble.conductor.conductor import Conductor
from rpi_camera_ensemble.config.acquisition import EnsembleAcquisitionConfig
from rpi_camera_ensemble.config.conductor import ConductorConfig

with Conductor(ConductorConfig(), EnsembleAcquisitionConfig.from_yaml("ensemble.yaml")) as c:
    c.setup_agents()
    c.initialize_acquisition("experiment_001", "session_01")
    c.start_preview(); c.start_recording()
    ...  # record
    c.stop_acquisition()
```

Or from the shell: `rce-conductor run --config ensemble.yaml --acquisition-path
experiment_001 --acquisition-name session_01 --duration 60`.

## Where to go next

- [Getting started](getting_started.md): install, configure one agent and one ensemble, record.
- [Tutorial](tutorial/raspberry_pi.md): prepare the Pis, record with two cameras, read and
  align the result.
- [Configuration](configuration.md): every field of the agent, ensemble and conductor configs.
- [Concepts](concepts.md): session lifecycle, agent state, failures, timing files.
- [Operations](operations.md): deployment, API token, REST API, monitoring and recovery.
- [API reference](api.md): the Python classes.

## Installation

```bash
pip install "rpi-camera-ensemble[conductor]"     # acquisition machine
pip install "rpi-camera-ensemble[agent,lgpio]"   # each Raspberry Pi
```

Python 3.11 or later. On the Pi, `picamera2` and `gpiod` come from the system packages and
the virtual environment needs `--system-site-packages`; see [Getting started](getting_started.md).

---

## Citation

If you use this software, please cite it using the metadata in
[CITATION.cff](https://github.com/MurineShiftWork/rpi-camera-ensemble/blob/main/CITATION.cff).

**Author:** Lars B. Rollik, [ORCID 0000-0003-0160-6971](https://orcid.org/0000-0003-0160-6971)

## Licence

BSD-3-Clause-NonCommercial: free to use, modify and redistribute for non-commercial research,
academic and educational purposes. Commercial use needs a separate licence. Full terms in
[LICENSE](https://github.com/MurineShiftWork/rpi-camera-ensemble/blob/main/LICENSE).
