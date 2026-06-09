import httpx

if __name__ == "__main__":
    from rpi_camera_ensemble.config.acquisition import (
        EnsembleAcquisitionConfig,
    )
    from rpi_camera_ensemble.config.camera.camera import CameraConfig

    pi_user = "pi"
    pi_user = "pi"
    cam_conf = CameraConfig()

    ensemble_cfg = EnsembleAcquisitionConfig(
        agents={"test1": {"api_url": "http://test.test", "camera_config": cam_conf}},
    )
    ensemble_cfg.initialize_session(
        acquisition_path="_test_subject/_test_subject__test_acq",
        acquisition_name="_test_subject__test_acq__basename",
    )  # this makes the uuid/start_time for all agents
    # ensemble_cfg.to_yaml(f"/home/{pi_user}/rce_cfg/ensemble_cfg.test.yaml")
    # ensemble_cfg.to_session_metadata_yaml(f"/home/{pi_user}/data/ensemble_cfg.test.init.yaml")
    acq_request = ensemble_cfg.get_agent_request(instance_name="test1")

    print("==========")
    response = httpx.post(
        "http://localhost:8876/api/v1/agent/acquisition/init",
        json=acq_request.model_dump(mode="json"),
    )

    print(response.json())
    print("==========")

    # TODO: push acq request to API

    print("==========")
