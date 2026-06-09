if __name__ == "__main__":
    from rpi_camera_ensemble.conductor.conductor import Conductor
    from rpi_camera_ensemble.config.acquisition import (
        EnsembleAcquisitionConfig,
    )
    from rpi_camera_ensemble.config.conductor import ConductorConfig
    # from rpi_camera_ensemble.config.camera.camera import CameraConfig
    # from rpi_camera_ensemble import API_PREFIX
    #
    # pi_user = "pi"
    # cam_conf = CameraConfig()
    #
    # ensemble_cfg = EnsembleAcquisitionConfig(
    #     agents={
    #         "rpi-11": {
    #             "api_url": f"http://192.0.2.111:8876/{API_PREFIX}",
    #             "camera_config": cam_conf,
    #         },
    #         "rpi-12": {
    #             "api_url": f"http://192.0.2.112:8876/{API_PREFIX}",
    #             "camera_config": cam_conf,
    #         },
    #         "rpi-13": {
    #             "api_url": f"http://192.0.2.113:8876/{API_PREFIX}",
    #             "camera_config": cam_conf,
    #         },
    #         "rpi-14": {
    #             "api_url": f"http://192.0.2.114:8876/{API_PREFIX}",
    #             "camera_config": cam_conf,
    #         }
    #     },
    # )
    # ensemble_cfg.to_yaml("/home/pi/.rce/example.yaml")

    # ensemble_cfg = EnsembleAcquisitionConfig.from_yaml("/home/pi/.rce/ensemble.yaml")
    _tests_data = __file__.replace("run_conductor_from_conf.py", "data")
    ensemble_cfg = EnsembleAcquisitionConfig.from_yaml(
        f"{_tests_data}/example.cameras.yaml"
    )

    c_cfg = ConductorConfig(data_dir="/tmp/rce_test_data")

    conductor = Conductor(config=c_cfg, ensemble_config=ensemble_cfg)
    conductor.start()
    conductor.setup_agents()
    conductor.initialize_acquisition(
        acquisition_path="_test_subject/_test_subject__test_acq",
        acquisition_name="_test_subject__test_acq__basename",
    )

    # conductor.config_to_file("/tmp/test.conf.yaml")
    print("==========")

    conductor.start_preview()
    conductor.start_recording()
    #    print("==========")
    conductor.stop_acquisition()
    #    print("==========")
    conductor.stop()

    # # Pattern 1: Convenience (everything automatic)
    # c = Conductor.from_acquisition_config(conductor_cfg, ensemble_cfg)
    # with c:
    #     c.initialize_acquisition(...)
    #
    # # Pattern 2: Controlled with context manager
    # with Conductor(conductor_cfg, ensemble_cfg) as c:
    #     c.setup_agents()  # Explicit
    #     c.initialize_acquisition(...)
    #
    # # Pattern 3: Fully manual
    # c = Conductor(conductor_cfg, ensemble_cfg)
    # c.start()
    # c.setup_agents()
    # c.initialize_acquisition(...)
