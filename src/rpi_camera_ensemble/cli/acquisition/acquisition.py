import logging
import signal
import sys
import time
from pathlib import Path


def create_cli_parser():
    import argparse

    parser = argparse.ArgumentParser(
        prog="rce-acquisition",
        description="RCE Acquisition: run local camera acquisition on a Raspberry Pi.",
    )
    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    p = subparsers.add_parser("run", help="Run a local acquisition session")
    p.add_argument(
        "--camera-config",
        "-c",
        type=str,
        required=True,
        help="Path to camera config YAML (CameraConfig model)",
    )
    p.add_argument(
        "--name", "-n", type=str, required=True, help="Acquisition name for file naming"
    )
    p.add_argument(
        "--output-dir",
        type=str,
        required=True,
        help="Directory where recordings are saved",
    )
    p.add_argument(
        "--instance-name",
        type=str,
        default="standalone",
        help="Camera instance name (default: standalone)",
    )
    p.add_argument(
        "--duration",
        type=float,
        default=None,
        help="Recording duration in seconds (omit to run until Ctrl+C)",
    )
    p.add_argument("--no-preview", action="store_true", help="Skip preview warmup")
    p.add_argument(
        "--log-level",
        type=str,
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
    )

    return parser


def _run(args) -> None:
    from rpi_camera_ensemble.acquisition.acquisition import Acquisition
    from rpi_camera_ensemble.config.acquisition import (
        AcquisitionPaths,
        AcquisitionSession,
        AcquisitionSettings,
    )
    from rpi_camera_ensemble.config.camera.camera import CameraConfig

    log = logging.getLogger("rce-acquisition")

    camera_config = CameraConfig.from_yaml(path=args.camera_config)

    # The output directory is the data root; the session path is relative to it
    session = AcquisitionSession(
        acquisition_path=Path(),
        acquisition_name=args.name,
    )
    settings = AcquisitionSettings()
    paths = AcquisitionPaths(
        data_root=Path(args.output_dir),
        acquisition_path=".",
        basename=args.name,
        instance_name=args.instance_name,
    )
    paths.ensure_dirs()

    acq = Acquisition(
        session=session,
        settings=settings,
        paths=paths,
        camera_config=camera_config,
        instance_name=args.instance_name,
    )

    shutdown = False
    acq_uuid = None

    def _signal_handler(sig, frame):
        nonlocal shutdown
        log.info("Interrupt received, stopping.")
        shutdown = True

    signal.signal(signal.SIGINT, _signal_handler)
    signal.signal(signal.SIGTERM, _signal_handler)

    try:
        if not args.no_preview:
            log.info("Starting preview.")
            acq.start_preview()

        log.info("Starting recording.")
        acq_uuid = acq.start_recording()

        if args.duration:
            deadline = time.monotonic() + args.duration
            while not shutdown and time.monotonic() < deadline:
                time.sleep(0.5)
        else:
            log.info("Recording. Press Ctrl+C to stop.")
            while not shutdown:
                time.sleep(0.5)

    finally:
        if acq_uuid is not None:
            log.info("Stopping recording.")
            acq.stop(acq_uuid)
        log.info("Done.")


def rce_acquisition_cli() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )
    parser = create_cli_parser()
    args = parser.parse_args()

    if args.command == "run":
        _run(args)
    else:
        parser.print_help()
        sys.exit(0)


if __name__ == "__main__":
    rce_acquisition_cli()
