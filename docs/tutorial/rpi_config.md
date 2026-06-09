# Configuration for RPi hardware and cameras

[DOCS: RPi camera software](https://www.raspberrypi.com/documentation/computers/camera_software.html)

[DOCS: picamera2](https://datasheets.raspberrypi.com/camera/picamera2-manual.pdf)

## Update firmware for more recent formats (e.g., HQ camera)
```shell
sudo rpi-update
```
## Install libcamera and rpicam-apps
```shell
sudo apt update
sudo apt install rpicam-apps libcamera-dev
```

## Test camera functionality
```shell
rpicam-hello
```

## Install Python dependencies
```shell
sudo apt install python3-picamera2 rpicam-apps
```

## Ensure enough GPU memory is allocated
Edit `/boot/config.txt` (< Trixie) or `/boot/firmware/config.txt` (Trixie and later):

- `Trixie and later`:
  ```ini
  # add `cma-512` to the existing line
  dtoverlay=vc4-kms-v3d,cma-512
  ```
- `Before Trixie`:
  ```ini
  gpu_mem=512
  ```

Check with: ```grep -i cma /proc/meminfo```
You should see a line like: `CmaTotal:       524288 kB`

`vcgencmd get_mem arm`
`vcgencmd get_mem gpu`
