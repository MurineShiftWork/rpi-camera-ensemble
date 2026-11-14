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

## Running acquisitions

The play restarts the agent whenever the wheel, the agent config or the unit changes, and a
restart ends any recording. Before changing anything, each host asks its agent for
`/api/v1/agent/acquisition/status` (on the Pi, port `agent_api_port`, default 8876) and
fails that host if `running` is true; the other hosts carry on. Stop the acquisition and run
the play again, or pass `-e force_restart=true` to restart anyway. A host whose agent does
not answer (first install, service stopped) is not checked.

If the agent is stopped during an acquisition anyway (`-e force_restart=true`,
`systemctl restart`, a reboot), the unit sends SIGTERM to the agent only
(`KillMode=mixed`). The agent stops the acquisition as a normal stop would, so the video is
finalised and the frame timestamps, TTL-in and emitter files are saved, then exits. The
acquisition process ignores SIGTERM and SIGINT and stops only when the agent tells it to.
systemd kills whatever is still running after `TimeoutStopSec=60`.

## Service user and sandbox

The agent runs as `app_user` (default `pi`). The play adds it to `video` (camera:
`/dev/media*`, `/dev/video*`, `/dev/dma_heap/*`) and `gpio` (`/dev/gpiochip*`), and the unit
sets the same groups as `SupplementaryGroups`, so access does not depend on the user's login
groups. A dedicated user works the same way: `-e app_user=rce` creates it with a home dir for
the agent config; the data dir then belongs to it. The play installs `acl`, which Ansible needs
to run tasks as a user other than the one it logs in as.

The unit sandboxes the agent: `NoNewPrivileges=yes`, `ProtectSystem=strict` with only
`data_dir` and `agent_log_dir` writable (plus its runtime dir `/run/rce-agent`), and
`PrivateTmp=yes`. Both dirs must exist when the unit starts; the play creates them. The unit
also waits for the mount that holds `data_dir` (`RequiresMountsFor`). `app_user`, `data_dir`
and `agent_log_dir` are in `group_vars/all.yaml`; set them per host in the inventory and the
agent config and the unit's `ReadWritePaths` follow. A hand-edited agent config that points
elsewhere needs the unit changed to match.

`pigpiod` (pigpio path only) runs with `-l` and listens on localhost only.

## Post-deploy check

After the restart each host checks its agent and fails when:

- `/api/v1/agent/status` does not answer within `verify_api_timeout_s` (default 60 s); the
  failure shows the last journal lines of the unit;
- the version the agent runs is not the one the play installed (`/api/v1/agent/info`
  `rce_version`; an agent without that endpoint is checked through the installed package);
- no camera is detected: the agent info lists no sensor and `rpicam-hello --list-cameras`
  finds none. `-e verify_camera=false` skips this, e.g. for a Pi without its camera.

It warns, without failing, when the clock is not NTP synchronised
(`timedatectl show -p NTPSynchronized`) or `vcgencmd get_throttled` is not `0x0`
(under-voltage, frequency capping, throttling or the soft temperature limit, now or since
boot). `-e verify_agent=false` skips the whole check.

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
8. Deploys agent config to `/home/pi/.rce/rce-agent.yaml` (hostname → `instance_name`, the
   hardware facts above under `hardware:`)
9. Installs and enables `rce-agent.service` (systemd)

## Boot config

The play reads the board from `/proc/device-tree/model` and sets the boot memory by model,
whatever the OS release:

- every model: `cma-<boot_cma_mb>` (default 512) on the `dtoverlay=vc4-kms-v3d` line, replacing
  another `cma-N` there; camera buffers come from CMA under the KMS driver. Without that line
  the play warns and leaves the file alone.
- Pi 4 and earlier: `gpu_mem=<boot_gpu_mem>` only when `boot_gpu_mem` is set; existing lines
  are kept. A Pi 5 has no `gpu_mem` split.

A change notifies a reboot; the play does not reboot. Override either value per host in the
inventory (e.g. `boot_cma_mb=256` on a 1 GB board).

## TTL library

Set in `group_vars/all.yaml`, or per host in the inventory:

```yaml
ttl_library: lgpio   # lgpio (default) or pigpio
gpiochip: auto       # header chip by label; or a label, or a number for /dev/gpiochipN
ttl_out_pin: 25      # BCM GPIO numbers (0 to 27); null disables the line
ttl_in_pin: 23
sensor_mode: null    # e.g. {output_size: [640, 480], bit_depth: 10}
```

These are rendered into the agent config under `hardware:` and are the defaults for every
session; a camera config in the ensemble YAML overrides a field only when it sets it. With
`auto` the agent looks up the chip with `gpiodetect` when it starts: `pinctrl-rp1` on a Pi 5,
`pinctrl-bcm2711` / `pinctrl-bcm2835` on earlier models. The chip number depends on the kernel
(RP1 is gpiochip4 on early Pi 5 kernels and gpiochip0 on current ones), so a fixed number can
break after a kernel upgrade.

Per host, the inventory format decides how a value is read. In the INI inventory a `key=value`
is parsed as a Python literal, so a disabled pin is `ttl_in_pin=None`; `null` there is the
string `"null"`, which the agent refuses at start. A `sensor_mode` mapping is easier to write
in YAML, in `host_vars/<host>.yaml` next to the inventory:

```yaml
# host_vars/<host>.yaml
ttl_in_pin: null
sensor_mode:
  output_size: [1332, 990]
  bit_depth: 10
```

## Templates

| Template | Destination |
|---|---|
| `agent-config.j2` | `/home/pi/.rce/rce-agent.yaml` |
| `rce-agent.service.j2` | `/etc/systemd/system/rce-agent.service` |
| `pigpiod.service.j2` | `/etc/systemd/system/pigpiod.service` (pigpio only) |
