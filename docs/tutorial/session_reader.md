# Session Reader

After a recording, use `RCESession` to load and inspect the data from the acquisition machine.

## Loading a session

```python
from rpi_camera_ensemble.io import RCESession

session = RCESession.from_directory("/data/recordings/experiment_001/")
```

Files are discovered by the `.rce.` namespace pattern. The prefix before `.rce.` is opaque — only the namespace and extension matter.

Pass `load=False` to discover files without reading them into memory:

```python
session = RCESession.from_directory("/path/to/session", load=False)
```

## Inspecting the session

```python
# Per-agent data
agent = session.agents["cam01"]
ttl_out = agent.ttl_out.loaded    # numpy structured array or None
ttl_in  = agent.ttl_in.loaded

# Conductor config (if present)
ensemble_cfg = session.conductor.ensemble.loaded

# Nested dict of present/loaded/error state per slot
print(session.summary())
```

## Validating session integrity

```python
from rpi_camera_ensemble.io import RCESession, validate_session

session = RCESession.from_directory("/data/recordings/experiment_001/")
qc = validate_session(session)
qc.print_report()
```

`validate_session` checks per agent:

- Frame count, effective fps, interval jitter, dropped frames
- H264 start-code header validity
- ffprobe video metadata (codec, resolution, duration) — skipped if ffprobe is not installed
- TTL-in pulse count

And cross-agent:

- TTL-in counts consistent across all agents
- Recording duration spread

`SessionQC.agents` is a dict of `AgentQC` dataclasses; `SessionQC.errors` and `.warnings` collect any issues found.
