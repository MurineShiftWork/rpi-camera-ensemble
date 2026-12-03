# Read and align a session

After a recording, collect the agent files (and the conductor's configs, if saved) into one
directory, as in [Record with two cameras](first_recording.md#6-collect-the-files). The reader
works on any machine; it needs only numpy and pydantic.

## Load

```python
from rpi_camera_ensemble.io import RCESession

session = RCESession.from_directory("session/")
print(session)            # runs, conductor files, agents
print(session.summary())  # per file slot: present, loaded, error
```

Files are found by the `.rce.` part of their names; the acquisition name before it is
opaque. If the directory holds several runs (an acquisition restarted into the same
directory), the latest is read with a warning; `session.runs` lists them and
`RCESession.from_directory(path, run="20260101120000")` selects one.
`rpi_camera_ensemble.readers.load_session(path)` is the same call.

`load=False` only finds the files, without reading them:

```python
session = RCESession.from_directory("session/", load=False)
session.agents["cam01"].video_h264.available     # Path or None
```

## What a session holds

```python
cam = session.agents["cam01"]
cam.ttl_out.loaded            # TTLData: per-frame timestamps
cam.ttl_in.loaded             # TTLData: external edges
cam.video_h264.available      # Path of the raw video
cam.video_mp4.available       # Path of the converted video, if present
cam.debug_acq_meta.available  # Path of the YAML with camera controls after warmup (not loaded)
cam.debug_ttl_tx.loaded       # TTLData: the pulse emitter's event log

session.conductor.ensemble.loaded   # dict: ensemble config with session UUID and start
session.conductor.cfg.loaded        # dict: conductor config
```

Each slot is an `RCEFile` with `available` (path), `loaded` (data), `error` (why loading
failed) and `recovered` (true when the timing data came from the minute-by-minute
checkpoint of a recording that did not stop cleanly; up to the last minute may be missing).

## Check the quality

```python
from rpi_camera_ensemble.io import validate_session

qc = validate_session(session)
qc.print_report()
qc.errors, qc.warnings                 # lists of messages
qc.agents["cam01"].n_dropped_frames    # per-camera AgentQC
```

Per camera it checks the frame count, effective frame rate against the configured one,
interval jitter, the largest gap and estimated dropped frames, that sensor timestamps
increase, the H.264 stream header, the TTL-in edge count and, if `ffprobe` is installed, the
video's codec, resolution and duration. Across cameras it compares TTL-in counts and the
spread of recording durations.

## Frames and time

`ttl_out` has one row per encoded frame, in video order:

```python
import numpy as np

ttl = session.agents["cam01"].ttl_out.loaded
sensor_ns = ttl.sensor_ts        # int64 ns, sensor clock: use for frame intervals
mono_ns = ttl.monotonic_ts       # int64 ns, the Pi's CLOCK_MONOTONIC at the frame callback

t_s = (sensor_ns - sensor_ns[0]) / 1e9         # frame times from the first frame
fps = 1 / np.median(np.diff(t_s))
```

Frame `i` of the video is row `i`. The sensor timestamp is the most precise frame time; the
monotonic time puts frames on the same clock as the TTL-in edges of that Pi.

## Aligning with another recording system

With the default `h264_ttl` encoder each frame also drives a pulse on the output pin. A
system that records those pulses (a DAQ, an ephys system) sees the k-th pulse for frame k,
provided it was recording before `start_recording`. Its own clock then maps onto frames
directly: pulse k at its time `T_k` is frame k.

The other direction uses the input pin: pulses from the other system (a trial start, a
sync train) arrive as edges in `ttl_in` on the Pi's clock, and each lands between two frames:

```python
edges = session.agents["cam01"].ttl_in.loaded
rising = edges.data == 1
edge_mono = edges.monotonic_ts[rising]           # current files; see below for older ones

frame_of_edge = np.searchsorted(mono_ns, edge_mono) - 1   # last frame before each edge
```

`ttl_in.timestamp` (float seconds, wall clock) is in every file; `monotonic_ts` and
`kernel_ts` (edge time from the GPIO driver) were added later. With lgpio, `kernel_ts` is in
nanoseconds; with pigpio it is a 32-bit microsecond tick that wraps about every 72 minutes,
so use `monotonic_ts` for long recordings. `anchor_start` and `anchor_stop` hold the
realtime, monotonic and boottime clocks read together at start and stop, for converting
between them.

## Several cameras

Each Pi has its own clock, so compare cameras through a shared signal rather than through
their timestamps: feed the same sync train into every Pi's input pin and align each camera
to it, or record every Pi's output pulses on one external system. `validate_session`
reports whether all cameras saw the same number of TTL-in edges.
