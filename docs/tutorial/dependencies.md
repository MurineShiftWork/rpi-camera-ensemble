# Dependencies

## System packages

```bash
sudo apt update
sudo apt install libgpiod2 gpiod python3-picamera2 rpicam-apps
```

- `libgpiod2` — runtime library for `lgpio` (TTL GPIO)
- `gpiod` — CLI tools (`gpiodetect`, `gpioget`) for diagnostics
- `python3-picamera2` — camera stack (system install, visible in venv via `--system-site-packages`)
- `rpicam-apps` — `rpicam-hello`, `rpicam-vid` etc.

## Python packages

```bash
pip install "rpi-camera-ensemble[agent,lgpio]"
```

- `lgpio` — chardev-based GPIO library, works on RPi 4 and RPi 5

### RPi 5 note

Use `gpiochip: 4` in the agent camera config (RP1 southbridge). RPi 4 uses `gpiochip: 0`.

## Legacy: pigpio

`pigpio` is no longer the default. It is unmaintained (last release 2021), the apt package was removed from Bookworm/Trixie, and it is architecturally incompatible with RPi 5.

If you need pigpio for an existing RPi 4 deployment, install the `[pigpio]` extra instead and see the automated deployment in `deploy/deploy.yaml` (`ttl_library: pigpio`).
