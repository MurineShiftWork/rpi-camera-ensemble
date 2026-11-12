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

# Install a downloaded release wheel instead of building one
ansible-playbook -i inventory.ini deploy.yaml \
    -e package_wheel=/path/to/rpi_camera_ensemble-0.6.3-py3-none-any.whl
```

The package is installed from a wheel so each Pi reports the release it runs
(`pip show rpi-camera-ensemble`). By default the wheel is built on the control machine from
`local_package_dir` (the checkout this playbook sits in), which must be a git checkout at a
release tag (`git checkout v0.6.3`), with `uv`, `python3 -m build` or pip available (checked
before any Pi is touched; Debian/Ubuntu python3 has no pip by default). A wheel with a dev or
the fallback version is refused unless `-e allow_dev_build=true`. Only the installed wheel is
kept in `/opt/rce/dist`.

The OS is not upgraded unless `-e apt_upgrade=true`: a dist-upgrade replaces the kernel,
firmware and libcamera of a rig and usually needs a reboot. The play warns at the end when a
reboot is pending (`/var/run/reboot-required`, or a newer installed kernel than the running
one).

## What it does

1. Checks Python version and GPIO/camera interface availability
2. Installs system packages (`gpiod`, `python3-picamera2`, `rpicam-apps`); `gpiod` brings the
   release's libgpiod (libgpiod2 on bookworm, libgpiod3 on trixie) for the diagnostic tools
3. lgpio path (default): no system library or daemon (lgpio uses the GPIO character device
   directly); the service sets `LG_WD` to its runtime dir for lgpio's notify FIFO
4. pigpio path (`-e ttl_library=pigpio`): builds v79 from source, deploys `pigpiod.service`
5. Builds (or takes) the `rpi-camera-ensemble` wheel and copies it to `/opt/rce/dist`
6. Creates a venv at `/opt/rce/venv` with `--system-site-packages`
7. Installs the wheel with `[agent,lgpio]` (or `[agent,pigpio]`) into the venv, prints the
   installed version, and restarts the agent if it changed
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
