# Prepare a Raspberry Pi

Steps for one Pi by hand. The [Ansible deployment](../operations.md#deployment) does all of
this for a fleet; read this page anyway to know what it sets up.

## 1. Operating system

Flash 64-bit Raspberry Pi OS (Bookworm or Trixie; Lite is enough) with Raspberry Pi Imager.
Set a unique hostname per Pi (`cam01`, `cam02`, ...), enable SSH and add your SSH key. A
static address or a DHCP reservation per Pi keeps `api_url` stable.

Synchronise the clock (NTP, the default with network access): the `ttl_in` wall-clock
timestamps and the file timestamps use it.

## 2. Camera stack

```bash
sudo apt update
sudo apt install -y python3-picamera2 rpicam-apps gpiod python3-lgpio
```

- `python3-picamera2`: the camera library, built against the system `libcamera` and numpy.
- `rpicam-apps`: `rpicam-hello`, `rpicam-vid` for checks without RCE.
- `gpiod`: `gpiodetect` (the agent finds the GPIO header chip with it) and `gpioget` for
  checking a TTL line.
- `python3-lgpio`: the GPIO library for the TTL pulses.

Check the camera:

```bash
rpicam-hello --list-cameras          # lists the sensor, e.g. imx219, and its modes
rpicam-vid -t 5000 -o test.h264      # five seconds of video
```

## 3. Camera memory

Camera buffers come from the CMA memory pool. Raise it on the `vc4-kms-v3d` overlay line of
`/boot/firmware/config.txt`:

```ini
dtoverlay=vc4-kms-v3d,cma-512
```

On a Pi 4 with an older OS that still uses `gpu_mem`, `gpu_mem=512` does the same. Reboot,
then check:

```bash
grep -i cma /proc/meminfo            # CmaTotal:  524288 kB
```

A 1 GB board may need `cma-256` and fewer camera buffers (`video_config.buffer_count`).

## 4. Install RCE

```bash
python3 -m venv --system-site-packages ~/rce-venv
~/rce-venv/bin/pip install "rpi-camera-ensemble[agent,lgpio]"
```

The venv must see the system packages, or `picamera2` is missing.

## 5. Wire the TTL lines

Defaults are BCM GPIO 25 for the frame pulse (output) and BCM GPIO 23 for external edges
(input), with a ground pin as reference. These are GPIO numbers, not header pin numbers
(GPIO 25 is header pin 22, GPIO 23 is header pin 16). The lines are 3.3 V: a 5 V signal
into the input pin needs a level shifter.

Find the header GPIO chip:

```bash
gpiodetect                           # e.g. gpiochip0 [pinctrl-rp1] (54 lines) on a Pi 5
```

The agent does this itself with `gpiochip: auto`.

## 6. Agent config and service

Write `~/.rce/rce-agent.yaml` (see [Configuration](../configuration.md#agent-config)):

```yaml
instance_name: cam01
data_dir: /data
log_dir: /home/pi/rce_log
```

Run it once in the foreground:

```bash
~/rce-venv/bin/rce-agent run --config ~/.rce/rce-agent.yaml
```

For unattended use, run it as a systemd service. A minimal unit
(`/etc/systemd/system/rce-agent.service`):

```ini
[Unit]
Description=RPi Camera Ensemble agent
After=network-online.target
Wants=network-online.target

[Service]
User=pi
SupplementaryGroups=video gpio
WorkingDirectory=/home/pi
RuntimeDirectory=rce-agent
Environment=LG_WD=/run/rce-agent
ExecStart=/home/pi/rce-venv/bin/rce-agent run --config /home/pi/.rce/rce-agent.yaml
KillMode=mixed
TimeoutStopSec=60
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

`KillMode=mixed` sends SIGTERM to the agent only, so it stops a running recording cleanly
before exiting. `LG_WD` gives lgpio a writable directory for its notification pipe. Enable it with `sudo systemctl enable --now rce-agent`; the deploy's unit
adds sandboxing on top.

## Legacy: pigpio

`pigpio` is no longer the default: it is unmaintained, not packaged for current Raspberry Pi
OS and does not work on a Pi 5. For an existing Pi 4 that needs it, install the `[pigpio]`
extra, run `pigpiod`, and set `ttl_library: pigpio`; the deploy does this with
`-e ttl_library=pigpio`.
