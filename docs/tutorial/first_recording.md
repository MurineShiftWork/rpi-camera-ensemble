# Record with two cameras

This tutorial records one session from two Pis, `cam01` and `cam02`, each prepared as in
[Prepare a Raspberry Pi](raspberry_pi.md) and running its agent. The acquisition machine has
`rpi-camera-ensemble[conductor]` installed.

## 1. Share a token

Pick one token for the ensemble and give it to every agent and to the conductor, so no one
else on the network can start or stop your cameras:

```bash
# on each Pi: add to ~/.rce/rce-agent.yaml, then restart the agent
api_token: "a-long-random-string"

# on the acquisition machine
export RCE_API_TOKEN="a-long-random-string"
```

## 2. Check the agents

```bash
curl http://cam01.local:8876/api/v1/agent/info
curl http://cam02.local:8876/api/v1/agent/info
```

Each answers with its version, `instance_name` and `capabilities`. `camera_models` lists the
sensor the agent found (e.g. `["imx219"]`); an empty list means no camera is detected: check
the ribbon cable before going on.

## 3. Write the ensemble config

`ensemble.yaml` on the acquisition machine:

```yaml
schema_version: 1
settings:
  max_recording_duration_sec: 1800       # 30 min safety limit, enforced on each Pi
agents:
  cam01:
    api_url: http://cam01.local:8876
    instance_name: cam01
    camera_config:
      description: top view
      picamera2:
        resolution: [1280, 960]
        framerate: 50
        controls: {Saturation: 1.0}      # colour
  cam02:
    api_url: http://cam02.local:8876
    instance_name: cam02
    camera_config:
      description: side view
      picamera2:
        resolution: [1280, 960]
        framerate: 50
        video_config:
          transform: {hflip: true, vflip: false}
```

```bash
rce-conductor config --validate ensemble.yaml
rce-conductor selftest --config ensemble.yaml
```

## 4. Look through the cameras

Preview serves a live MJPEG stream from each Pi. In Python:

```python
from rpi_camera_ensemble.conductor.conductor import Conductor
from rpi_camera_ensemble.config.acquisition import EnsembleAcquisitionConfig
from rpi_camera_ensemble.config.conductor import ConductorConfig
from pathlib import Path

ensemble = EnsembleAcquisitionConfig.from_yaml("ensemble.yaml")
conductor = Conductor(ConductorConfig(data_dir=Path.home() / "rce_data"), ensemble)
conductor.start()
conductor.setup_agents()
conductor.initialize_acquisition("tutorial", "run01")
conductor.start_preview()
```

Open `http://cam01.local:8001/stream.mjpg` and `http://cam02.local:8001/stream.mjpg` in a
browser to adjust focus and framing.

## 5. Record

Start whatever records the TTL pulses on the other side (a DAQ, an ephys system) first, so
it sees the first frame's pulse. Then:

```python
import time

conductor.start_recording()
time.sleep(60)
print(conductor.acquisition_status()["cam01"]["debug_info"])   # frames, fps, gaps
result = conductor.stop_acquisition()
print(result.ok, {name: r.success for name, r in result.items()})
conductor.stop()
```

Every command returns one result per agent and raises `EnsembleError` if any failed. To go
on without a failed camera, pass `raise_on_failure=False` and check `result.failed`.

The same session without Python:

```bash
rce-conductor run --config ensemble.yaml --acquisition-path tutorial \
    --acquisition-name run01 --duration 60
```

## 6. Collect the files

Each Pi holds its files under `data_dir/tutorial/`; the conductor saved the configs under
`~/rce_data/tutorial/`. Copy everything into one directory:

```bash
mkdir -p session/
cp ~/rce_data/tutorial/* session/
rsync -a pi@cam01.local:/data/tutorial/ session/
rsync -a pi@cam02.local:/data/tutorial/ session/
```

## 7. Check and convert

```python
from rpi_camera_ensemble.io import RCESession, validate_session

session = RCESession.from_directory("session/")
validate_session(session).print_report()
```

The report lists each camera's frame count, effective frame rate, interval jitter, largest
gap and estimated dropped frames, and whether the cameras agree on TTL-in counts.

The video is a raw H.264 stream. Wrap it in a container for players and analysis tools
without re-encoding:

```bash
ffmpeg -framerate 50 -i session/run01.rce.cam01.<timestamp>.video.h264 \
    -c copy session/run01.rce.cam01.<timestamp>.video.h264.mp4
```

The reader picks up the `.video.h264.mp4` file next to the original. Next:
[Read and align a session](session_reader.md).
