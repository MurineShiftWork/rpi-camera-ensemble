if __name__ == "__main__":
    from rpi_camera_ensemble import API_PREFIX
    from rpi_camera_ensemble.conductor.conductor import Conductor
    from rpi_camera_ensemble.config.acquisition import (
        EnsembleAcquisitionConfig,
    )
    from rpi_camera_ensemble.config.camera.camera import CameraConfig
    from rpi_camera_ensemble.config.conductor import ConductorConfig

    pi_user = "pi"
    pi_user = "pi"
    cam_conf = CameraConfig()

    ensemble_cfg = EnsembleAcquisitionConfig(
        agents={
            "rce3": {
                "api_url": f"http://192.168.1.131:8876/{API_PREFIX}",
                "camera_config": cam_conf,
            }
        },
    )

    c_cfg = ConductorConfig()

    conductor = Conductor(config=c_cfg, ensemble_config=ensemble_cfg)
    conductor.start()
    conductor.setup_agents()
    conductor.initialize_acquisition(
        acquisition_path="_test_subject/_test_subject__test_acq",
        acquisition_name="_test_subject__test_acq__basename",
    )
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
    # x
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
