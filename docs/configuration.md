# Configuration

RCE has three configs, all YAML files backed by pydantic models:

| Config | Where | Model | Template |
|---|---|---|---|
| Agent | each Pi | `AgentConfig` | `rce-agent config --to-template agent.yaml` |
| Ensemble | acquisition machine | `EnsembleAcquisitionConfig` | `rce-conductor config --to-template ensemble.yaml` |
| Conductor | acquisition machine (Python) | `ConductorConfig` | `ConductorConfig.create_default_file("conductor.yaml")` |

Agent and ensemble configs are checked strictly: a key the model does not know is an error,
so a misspelt field fails loudly instead of silently taking its default. `--validate` on
either CLI checks a file without starting anything. Working examples are in
[`examples/configs`](https://github.com/MurineShiftWork/rpi-camera-ensemble/tree/main/examples/configs).

## Agent config

One per Pi. The deploy renders it to `~/.rce/rce-agent.yaml` of the service user.

| Field | Default | Meaning |
|---|---|---|
| `instance_name` | required | Unique name of this agent; letters, digits, `-`, `_`, not `conductor`. Part of every file name. |
| `api_host` | `0.0.0.0` | Address the API listens on. |
| `api_port` | `8876` | API port (1024 to 65535). |
| `api_token` | none | Bearer token required on commands, logs and config; else `$RCE_API_TOKEN`; neither leaves the API open (with a warning). |
| `data_dir` | current dir | Root of all recordings; an acquisition cannot write outside it. |
| `log_dir` | current dir | Agent and acquisition logs. |
| `log_level` | `DEBUG` | Log level. |
| `max_log_dir_size`, `max_log_files`, `log_check_interval` | 1 GB, 1000, 600 s | Log rotation limits and how often they are checked. |
| `debug` | `false` | FastAPI debug mode. |
| `hardware` | see below | Facts of this Pi, used where a camera config leaves them to the agent. |

`rce-agent run` also takes most fields as flags (`--instance-name`, `--api-port`,
`--data-dir`, ...), which override the file.

### `hardware`

| Field | Default | Meaning |
|---|---|---|
| `gpiochip` | `auto` | GPIO chip of the 40-pin header. `auto` finds it by label (`pinctrl-rp1` on a Pi 5, `pinctrl-bcm2711` / `pinctrl-bcm2835` earlier) using `gpiodetect`; a label selects that chip; a number is `/dev/gpiochipN`. Prefer a label: the Pi 5 chip is gpiochip4 on early kernels and gpiochip0 on current ones. |
| `ttl_library` | `lgpio` | `lgpio` (Pi 4 and Pi 5) or `pigpio` (legacy, Pi 4 only, needs the `pigpiod` daemon). |
| `ttl_out_pin` | `25` | BCM GPIO number for the frame pulse; `null` disables it. |
| `ttl_in_pin` | `23` | BCM GPIO number for external edges; `null` disables it. |
| `sensor_mode` | none | picamera2 sensor mode, e.g. `{output_size: [640, 480], bit_depth: 10}`; unset lets picamera2 choose from the resolution. |

Pins are BCM GPIO numbers (0 to 27), not physical header pin numbers.

## Ensemble config

One per rig, on the acquisition machine.

```yaml
schema_version: 1
api_token: null            # or $RCE_API_TOKEN; never written to saved session files
settings:
  max_recording_duration_sec: 10800
agents:
  cam01:                   # the agent's name in results and logs
    api_url: http://cam01.local:8876
    instance_name: cam01   # optional: setup fails if the agent reports another name
    camera_config:
      description: top view
      picamera2: {resolution: [1280, 960], framerate: 30}
```

| Field | Default | Meaning |
|---|---|---|
| `schema_version` | `1` | Format version. A file newer than the installed release supports is refused with a request to update. |
| `api_token` | none | Token sent to every agent; else `$RCE_API_TOKEN`. |
| `settings.max_recording_duration_sec` | 10800 (3 h) | Each agent stops its recording after this long, on its own clock (1 s to 24 h). The disk-space check uses it. |
| `agents.<name>.api_url` | required | `http(s)://host:port`; the client adds `/api/v1` (a URL that already ends with it works too). |
| `agents.<name>.instance_name` | none | If set, the agent must report this name. |
| `agents.<name>.camera_config` | required | Camera settings for this agent (below); `{}` takes every default. |
| `session` | none | Filled in by the conductor at init (UUID, path, name, start time); leave it out. |

### `camera_config`

| Field | Default | Meaning |
|---|---|---|
| `description` | `""` | Free text, saved with the session. |
| `backend` | `picamera2` | `picamera2`, or `fake` for a timer instead of a sensor (testing without a camera, see [Concepts](concepts.md#fake-camera)). |
| `min_warmup_before_recording` | `2.0` | Seconds the camera runs before a recording may start, so auto exposure settles. |
| `freeze_camera_controls_before_recording` | `true` | Switch auto exposure and white balance off when the recording starts and hold the exposure, gain and colour gains the camera reached (or the values set in `controls`), so they cannot drift. |
| `preview_stream_enabled` | `true` | Serve an MJPEG preview stream during preview. |
| `picamera2` | see below | Camera, encoder and stream settings. |
| `ttl` | see below | TTL pins and pulse settings. |

### `camera_config.picamera2`

| Field | Default | Meaning |
|---|---|---|
| `resolution` | `[960, 720]` | Width and height of the recorded stream. |
| `framerate` | `100` | Frames per second. There is no fixed cap: the reachable rate depends on the sensor mode and is checked when the camera starts. |
| `sensor_mode` | none | Overrides `hardware.sensor_mode` for this session. |
| `pixel_format` | `YUV420` | Format of the main stream. |
| `encoder_type` | `h264_ttl` | `h264_ttl` records video, the per-frame timestamps (`ttl_out`) and a TTL pulse per frame; `h264` records video only. |
| `encoder_params.bitrate` | `10000000` | Bits per second; a cap at the configured frame rate (see below). |
| `encoder_params.iperiod` | `30` | Frames between key frames. |
| `encoder_params.repeat` | `true` | Repeat stream headers before every key frame. |
| `controls` | see below | libcamera controls applied at start. |
| `video_config.transform` | `{vflip: false, hflip: false}` | Flip the image. |
| `video_config.buffer_count` | `24` | Camera buffers (1 to 24); fewer use less CMA memory. |
| `preview_stream` | see below | MJPEG preview settings. |

Default `controls`:

```yaml
controls:
  AeEnable: true
  AwbEnable: true
  AeExposureMode: 1        # 0 normal, 1 short, 2 long
  NoiseReductionMode: 1    # 0 off, 1 fast
  Saturation: 0            # 0 greyscale, 1 full colour
```

The recording is greyscale by default (`Saturation: 0`); set `Saturation: 1` for colour.
The frame duration is fixed to `1/framerate`; do not set `FrameDurationLimits` here.

Manual image controls, all unset by default (left to auto exposure and the tuning file):

```yaml
controls:
  ExposureTime: 7500   # us, at most 1e6 / framerate (8333 at 120 fps)
  AnalogueGain: 4.0    # >= 1
  Contrast: 1.5        # 0-32, 1 is neutral
  Brightness: 0.1      # -1 to 1, 0 is neutral
```

Set them when a dim scene uses only part of the 8-bit range: the image has to fill the range
before encoding, because stretching it afterwards brings out the compression blocks. Agents
older than these fields reject a config that sets them.

The bitrate is a cap at the configured frame rate: the encoder writes the frame rate into
the stream header, so the Pi hardware encoder budgets `bitrate / framerate` per frame. Below
the cap the size follows image noise, so a dark scene at high gain reaches it first.

Default `preview_stream`:

```yaml
preview_stream:
  host: 0.0.0.0
  port: 8001
  endpoint: /stream.mjpg
  resolution: [640, 480]
  pixel_format: YUV420
  quality: 70              # JPEG quality, 1 to 100
  max_framerate: 20
```

Open `http://<pi>:8001/stream.mjpg` in a browser during preview.

### `camera_config.ttl`

| Field | Default | Meaning |
|---|---|---|
| `library` | `agent` | `lgpio`, `pigpio`, or `agent` for `hardware.ttl_library`. |
| `gpiochip` | `agent` | A chip label or number, or `agent` for `hardware.gpiochip`. |
| `out_pin` | `agent` | BCM GPIO number for the frame pulse, `null` to disable, or `agent`. |
| `in_pin` | `agent` | BCM GPIO number for external edges, `null` to disable, or `agent`. |
| `out_duration_us` | `1000` | Pulse width in microseconds (1 to 100000). |
| `out_mode` | `queue` | `queue`: lgpio's TX thread times the pulse (non-blocking; the queue can fill at high frame rates). `direct`: the frame callback drives the pin high, waits the pulse width and drives it low (no queue; blocks the camera thread for the pulse width). |

Leave the `agent` fields alone unless a session needs different pins: the agent config knows
the Pi it runs on. The pulse width must stay below the frame interval.

## Conductor config

Used from Python; `rce-conductor` builds one from its flags.

| Field | Default | Meaning |
|---|---|---|
| `log_dir` | `~/rce_log` | Conductor logs. |
| `data_dir` | none | If set, the conductor saves the ensemble config (with the session) and its own config for each acquisition under `data_dir/acquisition_path`. |
| `log_level`, `max_log_dir_size`, `max_log_files`, `log_check_interval` | `INFO`, 1 GB, 1000, 600 s | Logging. |
| `max_recording_duration_sec` | 10800 | The conductor stops all agents when a recording runs longer (counted from `start_recording`); it warns at 90 %. |
| `enable_heartbeat`, `heartbeat_interval` | `true`, 5 s | Background status check of each agent. |
| `request_timeout` | 15 s | Status, preview and record requests. |
| `init_timeout` | 60 s | Init requests (camera start and warmup). |
| `stop_timeout` | 45 s | Stop and reset requests (stop and save). |

The timeouts are set above what the agent itself allows for each call, so the conductor
does not give up while a Pi is still working (see [Concepts](concepts.md)).

## Saving and loading configs

Every config model reads and writes YAML:

```python
from rpi_camera_ensemble.config.acquisition import EnsembleAcquisitionConfig
from rpi_camera_ensemble.config.conductor import ConductorConfig

cfg = EnsembleAcquisitionConfig.from_yaml("ensemble.yaml")
cfg.to_yaml("ensemble_copy.yaml")

ConductorConfig.create_default_file("conductor.yaml", log_level="DEBUG")
conductor_cfg = ConductorConfig.from_yaml("conductor.yaml")
```
