import argparse
import sys
from pathlib import Path
from typing import Any

from rpi_camera_ensemble.agent.agent import Agent
from rpi_camera_ensemble.cli.agent.parser import (
    _add_cmd_parser_config,
    create_cli_parser,
)
from rpi_camera_ensemble.config.agent import AgentConfig
from rpi_camera_ensemble.utils import setup_process_logger


class AgentCLI:
    """RPI Camera Ensemble Agent CLI"""

    config: AgentConfig

    def __init__(self, args: argparse.Namespace | dict[str, Any]):
        self.args = args
        self.logger = setup_process_logger(
            log_level=getattr(args, "log_level", None) or "INFO", logger_name="AgentCLI"
        )

    # HELPER METHODS
    def _args_to_config_dict(self) -> dict[str, Any]:
        """Convert command line arguments to configuration dictionary."""
        config_dict = self.args.__dict__.copy()

        # Remove CLI-specific fields that aren't part of AgentConfig
        non_config_fields = {"command", "config", "validate", "to_template"}
        for field in non_config_fields:
            config_dict.pop(field, None)

        # Remove None values to let defaults take effect
        config_dict = {k: v for k, v in config_dict.items() if v is not None}

        return config_dict

    def _load_and_validate_config(self) -> AgentConfig:
        """Load config from file and CLI args; validate and return AgentConfig."""
        assert isinstance(self.args, argparse.Namespace)
        config_dict = {}

        # Load base configuration from file if specified
        if self.args.config:
            self.logger.info(f"Loading configuration from file: {self.args.config}")
            try:
                config = AgentConfig.from_yaml(self.args.config)
                config_dict = config.model_dump()
                self.logger.info("Successfully loaded configuration from YAML file")
            except Exception as e:
                self.logger.error(
                    f"Failed to load configuration from {self.args.config}: {e}"
                )
                sys.exit(1)

        # Override with command line arguments
        cli_config = self._args_to_config_dict()
        if cli_config:
            self.logger.debug("Applying command line argument overrides")
            for key, value in cli_config.items():
                if key in config_dict and config_dict[key] != value:
                    self.logger.debug(
                        f"Overriding config[{key}]: {config_dict[key]} -> {value}"
                    )
                else:
                    self.logger.debug(f"Setting config[{key}]: {value}")
                config_dict[key] = value

        # Create AgentConfig object (this will validate required fields)
        try:
            self.logger.debug("Creating AgentConfig object")
            config = AgentConfig(**config_dict)
            self.logger.debug(
                "Configuration created successfully for instance: "
                f"{config.instance_name}"
            )
            return config
        except Exception as e:
            self.logger.error(f"Failed to create configuration: {e}")
            self.logger.error(
                "Hint: Make sure to specify --instance-name "
                "or provide a config file with instance_name"
            )
            sys.exit(1)

    # HANDLERS
    def handle_config_command(self) -> None:
        """Handle the config command operations."""
        assert isinstance(self.args, argparse.Namespace)
        # Check if any operation was specified
        if not bool(
            getattr(self.args, "validate", False)
            or getattr(self.args, "to_template", None)
        ):
            config_parser = _add_cmd_parser_config()
            config_parser.print_help()
            return

        # Handle --validate operation
        if getattr(self.args, "validate", False):
            if not self.args.validate:
                self.logger.error("--validate requires a config file to be specified")
                sys.exit(1)

            try:
                self.logger.info(f"Validating configuration file: {self.args.validate}")
                config = AgentConfig.from_yaml(self.args.validate)
                self.logger.info("✓ Configuration file is valid")
                self.logger.info(f"Instance name: {config.instance_name}")
                self.logger.info(
                    f"API published on: {config.api_host}:{config.api_port}"
                )
            except Exception as e:
                self.logger.error(f"✗ Configuration validation failed: {e}")
                sys.exit(1)

        # Handle --to-template operation
        if getattr(self.args, "to_template", None):
            try:
                self.logger.info(
                    f"Generating configuration template: {self.args.to_template}"
                )

                # Create a default config with a placeholder instance name
                default_config = AgentConfig(instance_name="template-instance-name")

                # Save to template file
                template_path = Path(self.args.to_template)
                assert not template_path.is_dir()

                template_path.parent.mkdir(parents=True, exist_ok=True)
                default_config.to_yaml(path=template_path)

                self.logger.info(
                    f"✓ Configuration template saved to: {self.args.to_template}"
                )
            except Exception as e:
                self.logger.error(f"✗ Failed to generate template: {e}")
                sys.exit(1)

    def run_agent(self) -> None:
        """Run the agent with the current configuration."""
        # Load and validate configuration
        self.config = self._load_and_validate_config()

        # Create and run agent
        try:
            self.logger.info("Initializing Agent")
            agent = Agent(config=self.config)
            self.logger.info(
                "Starting agent server on "
                f"{self.config.api_host}:{self.config.api_port}"
            )
            self.logger.info("Agent is running. Press Ctrl+C to stop.")

            # Run forever (until interrupted)
            agent.run_forever()

        except KeyboardInterrupt:
            self.logger.info("Received interrupt signal, shutting down agent")
        except Exception as e:
            self.logger.error(f"Agent failed with error: {e}")
            sys.exit(1)
        finally:
            self.logger.info("Agent stopped")

    def run_command(self, command: str) -> None:
        """Execute the specified command."""
        if command == "run":
            self.run_agent()
        elif command == "config":
            self.handle_config_command()
        else:
            self.logger.error(f"Unknown command: {command}")
            sys.exit(1)


def rce_agent_cli() -> None:
    """Main entry point for rce-agent CLI."""
    parser = create_cli_parser()
    args = parser.parse_args()

    if args.command:
        cli = AgentCLI(args=args)
        cli.run_command(command=args.command)
    else:
        parser.print_help()
        sys.exit(0)


if __name__ == "__main__":
    # sys.argv += ["config"]
    # sys.argv += ["config", "--to-template", "/home/pi/rce_data/agent.template.yaml"]  # noqa: E501
    # sys.argv += ["config", "--validate", "/home/pi/rce_data/agent.template.yaml"]

    # sys.argv += ["run"]
    sys.argv += ["run", "--config", "/home/pi/rce_data/agent.test.yaml"]
    # sys.argv += ["run", "--config", "/home/pi/rce_data/agent.template.yaml"]

    rce_agent_cli()
