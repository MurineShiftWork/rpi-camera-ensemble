from rpi_camera_ensemble.agent.agent import Agent
from rpi_camera_ensemble.config.agent import AgentConfig


def main():
    # AgentConfig.from_yaml()
    cfg = AgentConfig(instance_name="rce3")
    cfg.data_dir = "/tmp/rce_data"
    cfg.log_dir = "/tmp/rce_log"
    agent = Agent(cfg)
    agent.run_forever()


if __name__ == "__main__":
    import logging

    logging.basicConfig(level=logging.DEBUG)

    main()
