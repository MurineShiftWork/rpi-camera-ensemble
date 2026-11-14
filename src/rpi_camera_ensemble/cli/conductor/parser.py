import argparse


def create_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rce-conductor",
        description="RCE Conductor: orchestrate multi-camera acquisition.",
    )
    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    _add_run_parser(subparsers)
    _add_config_parser(subparsers)

    return parser


def _add_run_parser(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("run", help="Run a synchronized acquisition session")

    p.add_argument(
        "--config", "-c", type=str, required=True, help="Ensemble YAML config file"
    )
    p.add_argument(
        "--acquisition-path",
        type=str,
        required=True,
        help="Output directory of this acquisition, relative to each agent data_dir",
    )
    p.add_argument(
        "--acquisition-name",
        type=str,
        required=True,
        help="Session/acquisition name used for file naming",
    )
    p.add_argument(
        "--duration",
        type=float,
        default=None,
        help="Recording duration in seconds (omit to run until Ctrl+C)",
    )
    p.add_argument(
        "--log-dir",
        type=str,
        default=None,
        help="Conductor log directory (default: ~/rce_log)",
    )
    p.add_argument(
        "--no-preview",
        action="store_true",
        help="Skip preview warmup before recording",
    )
    p.add_argument(
        "--log-level",
        type=str,
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
    )


def _add_config_parser(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("config", help="Validate or template conductor config")
    p.add_argument(
        "--validate", type=str, metavar="FILE", help="Validate an ensemble YAML file"
    )
    p.add_argument(
        "--to-template",
        type=str,
        metavar="FILE",
        help="Write a default ensemble config template to FILE",
    )
