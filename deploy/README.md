# deploy/

Ansible playbook to provision Raspberry Pi fleet as RCE camera agents.

## Requirements

- Ansible installed on the acquisition machine (`pip install ansible`)
- SSH key access to all Pis (`ssh-copy-id pi@<host>`)

## Quick start

```bash
cd deploy/

# Copy and edit the inventory
cp inventory.example.ini inventory.ini
# edit inventory.ini — add all Pi hostnames/IPs

# Run (lgpio default)
ansible-playbook -i inventory.ini deploy.yaml

# Override to pigpio (legacy RPi 4 only)
ansible-playbook -i inventory.ini deploy.yaml -e ttl_library=pigpio
```

## What it does

1. Checks Python version and GPIO/camera interface availability
2. Installs system packages (`gpiod`, `python3-picamera2`, `rpicam-apps`); `gpiod` brings the
   release's libgpiod (libgpiod2 on bookworm, libgpiod3 on trixie) for the diagnostic tools
3. lgpio path (default): no system library or daemon (lgpio uses the GPIO character device
   directly); the service sets `LG_WD` to its runtime dir for lgpio's notify FIFO
4. pigpio path (`-e ttl_library=pigpio`): builds v79 from source, deploys `pigpiod.service`
5. Syncs the `rpi-camera-ensemble` package to `/opt/rce`
6. Creates a venv at `/opt/rce/venv` with `--system-site-packages`
7. Installs `rpi-camera-ensemble[agent,lgpio]` (or `[agent,pigpio]`) into the venv
8. Deploys agent config to `/home/pi/.rce/rce-agent.yaml` (hostname → `instance_name`)
9. Installs and enables `rce-agent.service` (systemd)

## TTL library

Set in `group_vars/all.yaml`:

```yaml
ttl_library: lgpio   # lgpio (default) or pigpio
gpiochip: 0          # RPi 4: 0, RPi 5: 4
```

## Templates

| Template | Destination |
|---|---|
| `agent-config.j2` | `/home/pi/.rce/rce-agent.yaml` |
| `rce-agent.service.j2` | `/etc/systemd/system/rce-agent.service` |
| `pigpiod.service.j2` | `/etc/systemd/system/pigpiod.service` (pigpio only) |
