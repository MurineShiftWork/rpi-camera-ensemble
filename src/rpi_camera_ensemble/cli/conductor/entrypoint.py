import logging
import signal
import sys
import time
from pathlib import Path

from rpi_camera_ensemble.cli.conductor.parser import create_cli_parser
from rpi_camera_ensemble.conductor.conductor import Conductor
from rpi_camera_ensemble.conductor.models import EnsembleError
from rpi_camera_ensemble.config.conductor import ConductorConfig

_ENSEMBLE_TEMPLATE = """\
schema_version: 1

settings:
  max_recording_duration_sec: 10800.0

agents:
  cam01:
    api_url: http://192.0.2.10:8876
    camera_config:
      ttl:
        library: lgpio
        gpiochip: 0
        out_pin: 25
        in_pin: 23
"""


def _run(args) -> int:
    """Run one acquisition; returns the exit code (1 if any agent failed)."""
    from rpi_camera_ensemble.config.acquisition import EnsembleAcquisitionConfig

    log = logging.getLogger("rce-conductor")

    ensemble_cfg = EnsembleAcquisitionConfig.from_yaml(path=args.config)

    if args.log_dir is not None:
        conductor_cfg = ConductorConfig(
            log_level=args.log_level.upper(), log_dir=Path(args.log_dir)
        )
    else:
        conductor_cfg = ConductorConfig(log_level=args.log_level.upper())

    conductor = Conductor(config=conductor_cfg, ensemble_config=ensemble_cfg)

    shutdown = False

    def _signal_handler(sig, frame):
        nonlocal shutdown
        log.info("Interrupt received, stopping acquisition.")
        shutdown = True

    signal.signal(signal.SIGINT, _signal_handler)
    signal.signal(signal.SIGTERM, _signal_handler)

    failed = False
    try:
        conductor.start()
        conductor.setup_agents()

        conductor.initialize_acquisition(
            acquisition_path=args.acquisition_path,
            acquisition_name=args.acquisition_name,
        )

        if not args.no_preview:
            log.info("Starting preview.")
            conductor.start_preview()

        log.info("Starting recording.")
        conductor.start_recording()

        if args.duration:
            deadline = time.monotonic() + args.duration
            while not shutdown and time.monotonic() < deadline:
                time.sleep(0.5)
        else:
            log.info("Recording. Press Ctrl+C to stop.")
            while not shutdown:
                time.sleep(0.5)

    except EnsembleError as e:
        log.error(str(e))
        failed = True

    finally:
        # Stop here to report the result; conductor.stop() then skips its own stop
        if conductor.agents and conductor.stop_pending:
            log.info("Stopping acquisition.")
            results = conductor.stop_acquisition(raise_on_failure=False)
            if results.failed and not failed:
                log.error(str(EnsembleError("stop_acquisition", results)))
                failed = True
        conductor.stop()
        log.info("Done." if not failed else "Done, with failures.")
    return 1 if failed else 0


def _config(args) -> None:
    from rpi_camera_ensemble.config.acquisition import EnsembleAcquisitionConfig

    if args.validate:
        try:
            EnsembleAcquisitionConfig.from_yaml(path=args.validate)
            print(f"OK: {args.validate}")
        except Exception as exc:
            print(f"Invalid: {exc}", file=sys.stderr)
            sys.exit(1)

    elif args.to_template:
        Path(args.to_template).write_text(_ENSEMBLE_TEMPLATE)
        print(f"Template written to {args.to_template}")

    else:
        create_cli_parser().parse_args(["config", "--help"])


def rce_conductor_cli() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )
    parser = create_cli_parser()
    args = parser.parse_args()

    if args.command == "run":
        sys.exit(_run(args))
    elif args.command == "config":
        _config(args)
    else:
        parser.print_help()
        sys.exit(0)


if __name__ == "__main__":
    rce_conductor_cli()
