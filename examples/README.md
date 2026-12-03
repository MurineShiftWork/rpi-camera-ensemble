# Examples

Working examples for common RCE usage patterns.

## Config files (`configs/`)

| File | Purpose |
|---|---|
| `agent.yaml` | Minimal agent config — copy to `/home/pi/.rce/rce-agent.yaml` and edit `instance_name` |
| `conductor.yaml` | Conductor config with default timeouts and heartbeat settings |
| `ensemble.yaml` | Ensemble config with one agent entry — defines cameras and API URLs |
| `ensemble.session.yaml` | Ensemble config with session block populated (output of `initialize_session()`) |
| `cameras.yaml` | Multi-camera ensemble with four cameras at different roles |

## Scripts

| Script | What it shows |
|---|---|
| `run_agent.py` | Start an agent process from config |
| `run_conductor.py` | Build conductor in code and run an acquisition |
| `run_conductor_from_conf.py` | Load conductor from ensemble YAML config |
| `run_api_client.py` | Call agent REST API directly |
| `conductor_async_demo.py` | Async conductor operation |
| `conductor_concurrent_demo.py` | Concurrent multi-agent operations |
| `make_acq_process.py` | Construct acquisition configs and session objects |

## Quick start

1. Copy `configs/agent.yaml` to the Pi, edit `instance_name` and paths, start with:
   ```bash
   rce-agent run --config agent.yaml
   ```

2. Copy `configs/ensemble.yaml` to the acquisition machine, edit the `api_url` entries, then:
   ```bash
   rce-conductor run --config ensemble.yaml --acquisition-path exp --acquisition-name exp_001 --duration 10
   ```
   `--acquisition-path` is relative to each agent's `data_dir`.

3. Copy the files from the Pis into one directory and load them with
   `rpi_camera_ensemble.io.RCESession.from_directory(...)`.

The documentation has a full tutorial: https://murineshiftwork.github.io/rpi-camera-ensemble/

See `../deploy/` for Ansible-based fleet provisioning.
