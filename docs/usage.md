# Usage

## Configuring cameras

Camera parameters are nested under each agent's `camera_config` key in the ensemble
YAML. All fields have defaults, so you only need to specify what differs from the
defaults.

Config files and API requests are checked strictly: a key the model does not know is
a validation error, so a misspelt field fails loudly instead of falling back to its
default. The ensemble YAML may carry `schema_version` (currently 1; a file without it
is read as version 1). A file with a newer `schema_version` than the installed
release supports is refused with an error asking to update rpi-camera-ensemble.

### Resolution and framerate

```yaml
agents:
  rpi-01:
    api_url: http://192.168.1.10:8876
    camera_config:
      picamera2:
        resolution: [1280, 960]   # width x height pixels
        framerate: 30             # frames per second (1-140)
        pixel_format: YUV420
```

### Video encoder settings

```yaml
camera_config:
  picamera2:
    encoder_type: h264_ttl        # h264 or h264_ttl (emits TTL on each frame)
    encoder_params:
      bitrate: 10000000           # bits/sec (10 Mbps)
      iperiod: 30                 # keyframe every N frames
```

The bitrate is a cap at the configured frame rate: the encoder writes the frame rate
into the stream header (`enable_sps_framerate`), so the Pi hardware encoder budgets
`bitrate / framerate` per frame. Below the cap the size follows image noise, so a dark
scene at high gain reaches it first.

### Exposure and colour controls

Auto-exposure and auto-white-balance are enabled by default.
Before recording starts the conductor freezes these values so they do not drift
during acquisition (`freeze_camera_controls_before_recording: true`).

Override default controls:

```yaml
camera_config:
  picamera2:
    controls:
      AeEnable: true
      AwbEnable: true
      AeExposureMode: 0           # 0=Normal, 1=Short, 2=Long
      Saturation: 0.0             # 0=greyscale, 1=full colour
      NoiseReductionMode: 1       # 0=off, 1=fast
```

### Preview stream

Each agent can serve a live MJPEG stream during preview for visual checks:

```yaml
camera_config:
  preview_stream_enabled: true
  picamera2:
    preview_stream:
      host: 0.0.0.0
      port: 8001
      endpoint: /stream.mjpg
      resolution: [640, 480]
      quality: 70
      max_framerate: 20
```

Access the stream from any browser at `http://<pi-ip>:8001/stream.mjpg`.

---

## TTL synchronisation

### Overview

Each agent emits a TTL pulse from a GPIO output pin (`out_pin`) on every encoded
frame and records edge timestamps from an external trigger on a GPIO input pin
(`in_pin`). This allows sub-millisecond alignment of video frames with external
hardware (e.g. behaviour tracking, ephys systems).

### Configuration

```yaml
camera_config:
  ttl:
    library: lgpio          # lgpio (RPi 4 + RPi 5) or pigpio (legacy)
    gpiochip: pinctrl-rp1   # chip label, or a number for /dev/gpiochipN
    out_pin: 25             # frame sync output (BCM GPIO number, 0 to 27)
    in_pin: 23              # external trigger input (BCM GPIO number)
    out_duration_us: 1000   # pulse width in microseconds
```

`library`, `gpiochip`, `out_pin` and `in_pin` default to `agent`: the values in the agent
config's `hardware` section, which the deploy renders per Pi. Set them in the ensemble only
to override the agent; `null` disables a pin.

The `h264_ttl` encoder type must be selected (default) for frame-sync output
pulses to be emitted.

### TTL data files

After acquisition, each agent writes two NPZ files:

| File | Contents |
|------|----------|
| `*.ttl_out.npz` | `sensor_ts` (int64 ns, from camera) and `monotonic_ts` (int64 ns, host clock) per frame |
| `*.ttl_in.npz` | `timestamp` (float64 s) and `data` (edge level) for each external trigger edge |

---

## Loading and validating a session

### Load all files

```python
from rpi_camera_ensemble.io import RCESession

session = RCESession.from_directory("/data/recordings/experiment_001")

# Access TTL data for a specific agent
ttl = session.agents["rpi-01"].ttl_out.loaded
print(ttl.sensor_ts[:5])   # first 5 frame timestamps in nanoseconds

# Access ensemble config saved by the conductor
ensemble_dict = session.conductor.ensemble.loaded
```

### Discovery without loading

Pass `load=False` to populate only the available file paths without reading data
(useful for large sessions where you only need a subset of files):

```python
session = RCESession.from_directory("/data/recordings/experiment_001", load=False)
# session.agents["rpi-01"].video_h264.available  -> Path or None
```

### Session summary

```python
import pprint
pprint.pprint(session.summary())
```

### Quality checks

```python
from rpi_camera_ensemble.io import RCESession, validate_session

session = RCESession.from_directory("/data/recordings/experiment_001")
qc = validate_session(session)
qc.print_report()
```

The report includes per-agent frame counts, effective fps, interval jitter,
dropped-frame estimates, TTL-in pulse counts, and cross-agent consistency checks.

---

## Monitoring during acquisition

Poll all agents for live status:

```python
# Blocking poll (one HTTP request per agent)
statuses = conductor.agent_status()
for s in statuses:
    print(s.agent_name, "ok" if s.ok else f"ERROR: {s.error}")

# Non-blocking cache from last heartbeat
healthy = conductor.agent_status_cached()

# Detailed acquisition state per agent
acq_statuses = conductor.acquisition_status()
```

---

## Recording duration limits

A hard limit is set in `ConductorConfig` and a per-session limit in
`AcquisitionSettings`. The conductor stops all agents automatically when the
limit is reached:

```python
from rpi_camera_ensemble.config.conductor import ConductorConfig
from rpi_camera_ensemble.config.acquisition import AcquisitionSettings, EnsembleAcquisitionConfig

conductor_cfg = ConductorConfig(
    max_recording_duration_sec=7200.0,   # 2-hour conductor hard limit
)

# Override per-session limit in the ensemble YAML:
# settings:
#   max_recording_duration_sec: 3600.0  # 1 hour
```

A warning is logged when 90% of the limit is consumed.

---

## Output file layout

Files written by each agent and by the conductor follow one naming pattern, built
and parsed by `rpi_camera_ensemble.naming`:

```
{basename}.rce.{component}.{timestamp}.{filetype}.{ext}
```

`component` is `conductor` or the agent's `instance_name` (letters, digits, `-` and
`_`). `timestamp` is the session start time, the same in every file of one run, so
it tells runs apart: if an acquisition is restarted into the same directory,
`load_session` reads the latest run (with a warning) and `run="YYYYmmddHHMMSS"`
selects another; `session.runs` lists them.

Example for a session named `session_01` with agents `rpi-01` and `rpi-02`:

```
experiment_001/
  session_01.rce.rpi-01.20260101120000.video.h264
  session_01.rce.rpi-01.20260101120000.ttl_out.npz
  session_01.rce.rpi-01.20260101120000.ttl_in.npz
  session_01.rce.rpi-02.20260101120000.video.h264
  session_01.rce.rpi-02.20260101120000.ttl_out.npz
  session_01.rce.rpi-02.20260101120000.ttl_in.npz
  session_01.rce.conductor.20260101120000.ensemble.yaml
  session_01.rce.conductor.20260101120000.cfg.yaml
```

The conductor writes both its own config and the full ensemble config (including
session UUID and start time) for reproducible documentation of every session.

---

## Saving and reusing configs

All config objects support YAML round-trips via ``ConfigMixin``:

```python
from rpi_camera_ensemble.config.acquisition import EnsembleAcquisitionConfig

# Load from file
cfg = EnsembleAcquisitionConfig.from_yaml("ensemble.yaml")

# Save a copy
cfg.to_yaml("ensemble_copy.yaml")

# Or use create_default_file for a default + overrides in one step
from rpi_camera_ensemble.config.conductor import ConductorConfig
ConductorConfig.create_default_file("conductor_default.yaml", log_level="DEBUG")
```
