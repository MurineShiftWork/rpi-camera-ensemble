# Concepts

## Agent and Conductor model

RPi Camera Ensemble is built around two roles: the **Conductor** and the **Agent**.

The **Agent** (`rpi_camera_ensemble.agent.Agent`) runs on each Raspberry Pi. It starts
a FastAPI HTTP server and owns the local camera acquisition process. The agent is
normally launched via the `rce-agent run` CLI command. Each agent is identified by a
unique `instance_name` (e.g. `rpi-01`) which appears in all output filenames.

The **Conductor** (`rpi_camera_ensemble.conductor.Conductor`) runs on a central
acquisition machine (not on the RPis). It holds an `AgentClient` for each configured
RPi, keeps a background asyncio event loop running in a daemon thread, and dispatches
HTTP commands concurrently to all agents. Commands are fired with `asyncio.gather` so
the network round-trip to each RPi happens in parallel rather than sequentially.

The conductor is configured via `ConductorConfig` (timeouts, heartbeat, log directory)
and the ensemble via `EnsembleAcquisitionConfig` (one `AgentAcquisitionConfig` entry
per RPi, each specifying the agent API URL and camera settings).

## Session lifecycle

A typical recording session follows four steps:

1. **`Conductor.start()`** - starts the background event loop, HTTP session, and
   optional heartbeat monitoring. If you use the conductor as a context manager this is
   called automatically on `__enter__`.

2. **`Conductor.setup_agents()`** - reads `EnsembleAcquisitionConfig.agents`, creates
   an `AgentClient` for each entry, and verifies network reachability with a 5-second
   timeout. A `ConnectionError` is raised for any unreachable agent.

3. **`Conductor.initialize_acquisition(acquisition_path, acquisition_name)`** - calls
   `EnsembleAcquisitionConfig.initialize_session()` to attach a fresh UUID and
   start timestamp, serializes per-agent YAML configs to `data_dir`, then POSTs the
   per-agent `AgentAcquisitionRequest` payload to every agent concurrently. Agents
   configure their camera and output paths at this point but do not yet record.

4. **`Conductor.start_recording()`** - signals every agent to begin video capture and
   TTL emission simultaneously. Returns a dict mapping agent name to success status.

To end a session call **`Conductor.stop_acquisition()`**, which sends the session UUID
to every agent as a guard against stale stop requests. `Conductor.stop()` (or
`__exit__`) then cancels background tasks, closes the shared HTTP session, and joins
the background thread.

The `start_preview()` method is available between `initialize_acquisition` and
`start_recording` to let the camera auto-exposure algorithm settle before recording
begins.

## TTL sync backends

Each agent can emit hardware TTL pulses to synchronise the camera frame timestamps
with external recording systems. Two GPIO backends are supported:

- **lgpio** (`LgpioTTLEmitter`) - uses the Linux chardev GPIO interface via the
  `lgpio` library. Works on both RPi 4 and RPi 5. Recommended for new deployments.
- **pigpio** (`PigpioTTLEmitter`) - uses the `pigpio` daemon with pre-built waveforms.
  Legacy option; requires the pigpio daemon to be running on the RPi.

The backend is selected by the `ttl_library` field in the camera config
(`"lgpio"` or `"pigpio"`). The `TTLEmitter` factory class returns the correct
implementation at runtime and raises `ImportError` if the requested library is not
installed.

## Integration with MSW (murineshiftwork)

When used inside the murineshiftwork ecosystem, the conductor is typically started from
a central session-control script. The pattern is:

```python
from rpi_camera_ensemble.config.conductor import ConductorConfig
from rpi_camera_ensemble.config.acquisition import EnsembleAcquisitionConfig
from rpi_camera_ensemble.conductor.conductor import Conductor

conductor_cfg = ConductorConfig.from_yaml("conductor.yaml")
ensemble_cfg = EnsembleAcquisitionConfig.from_yaml("ensemble.yaml")

conductor = Conductor.from_acquisition_config(conductor_cfg, ensemble_cfg)

with conductor:
    conductor.initialize_acquisition("2026-06-14", "session_001")
    conductor.start_recording()
    # ... wait for recording duration ...
    conductor.stop_acquisition()
```

`Conductor.from_acquisition_config` is a convenience factory that calls `start()` and
`setup_agents()` in sequence, so the conductor is ready to accept acquisition commands
immediately after construction.
