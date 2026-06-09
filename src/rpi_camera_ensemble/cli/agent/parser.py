import argparse


def _add_cmd_parser_config(
    parent: argparse._SubParsersAction | None = None,
) -> argparse.ArgumentParser:
    if parent:
        parser_config = parent.add_parser("config", help="Manage agent configuration")
    else:
        parser_config = argparse.ArgumentParser(
            description="Manage agent configuration"
        )

    # Group 1: Config file options
    # config_group = parser_config.add_argument_group("Config file options")
    # config_group.add_argument("--config", "-c", type=str, help="Path to YAML configuration file")  # noqa: E501

    # Group 2: Operations
    operations_group = parser_config.add_argument_group("Operations")
    operations_group.add_argument(
        "--validate", type=str, dest="validate", help="Validate the configuration file"
    )
    operations_group.add_argument(
        "--to-template",
        type=str,
        dest="to_template",
        help="Generate a configuration template and save to specified output file",
    )
    return parser_config


def _add_cmd_parser_run(subparsers: argparse._SubParsersAction) -> None:
    run_parser = subparsers.add_parser("run", help="Run the agent")

    # Group 1: Config file options
    config_group = run_parser.add_argument_group("Config file options")
    config_group.add_argument(
        "--config", "-c", type=str, help="Path to YAML configuration file"
    )

    # Group 2: Config override options
    override_group = run_parser.add_argument_group("Config override options")

    # Individual configuration arguments
    override_group.add_argument(
        "--instance-name",
        type=str,
        help="Agent instance name (required if no config file)",
    )

    override_group.add_argument(
        "--api-host",
        type=str,
        help="API host address (default: 0.0.0.0)",
    )

    override_group.add_argument(
        "--api-port", type=int, help="API port number (default: 8876)"
    )

    override_group.add_argument(
        "--log-level",
        type=str,
        choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
        help="Logging level (default: DEBUG)",
    )

    override_group.add_argument(
        "--max-log-dir-size",
        type=int,
        help="Maximum log directory size in bytes (default: 1GB)",
    )

    override_group.add_argument(
        "--max-log-files",
        type=int,
        help="Maximum number of log files (default: 1000)",
    )

    override_group.add_argument(
        "--log-check-interval",
        type=int,
        help="Log check interval in seconds (default: 600)",
    )

    override_group.add_argument(
        "--log-dir",
        type=str,
        help="Log directory path (default: /home/pi/log)",
    )

    override_group.add_argument(
        "--data-dir",
        type=str,
        help="Data directory path (default: /home/pi/data)",
    )

    override_group.add_argument(
        "--debug", action="store_true", help="Enable debug mode for API"
    )


def create_cli_parser() -> argparse.ArgumentParser:
    """Create the argument parser for rce-agent CLI."""
    parser = argparse.ArgumentParser(
        prog="rce-agent", description="RPI Camera Ensemble Agent CLI"
    )

    subparsers = parser.add_subparsers(dest="command", help="Available commands")
    _add_cmd_parser_config(parent=subparsers)
    _add_cmd_parser_run(subparsers=subparsers)

    return parser
