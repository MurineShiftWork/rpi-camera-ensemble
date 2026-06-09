if __name__ == "__main__":
    # Cam config
    from rpi_camera_ensemble.config.camera.camera import CameraConfig

    cam_conf = CameraConfig()

    # Ensemble Acq config

    from rpi_camera_ensemble.config.acquisition import EnsembleAcquisitionConfig

    ensemble_cfg = EnsembleAcquisitionConfig(
        agents={"test1": {"api_url": "http://test.test", "camera_config": cam_conf}},
    )
    ensemble_cfg.initialize_session(
        acquisition_path="_test_subject/_test_subject__test_acq",
        acquisition_name="_test_subject__test_acq__basename",
    )  # this makes the uuid/start_time for all agents
    ensemble_cfg.to_yaml("/tmp/rce_test_data/ensemble_cfg.test.yaml")
    ensemble_cfg.to_session_metadata_yaml(
        "/tmp/rce_test_data/ensemble_cfg.test.init.yaml"
    )

    from rpi_camera_ensemble.config.acquisition import AcquisitionPaths

    # =====================
    # Conductor makes request to Agent: init_acquisition() -> later start preview/record
    acq_request = ensemble_cfg.get_agent_request(instance_name="test1")

    # =====================
    # Agent completes the Paths, instance_name
    instance_name = "rpi_alex"
    acquisition_paths = AcquisitionPaths(
        data_root="/tmp/rce_test_data",
        acquisition_path="_test_subject/_test_subject__test_acq",  # nested path supported
        basename="_test_subject__test_acq__basename",
        instance_name=instance_name,
    )
    acquisition_paths.ensure_dirs()

    # =====================
    # Agent creates process
    from rpi_camera_ensemble.acquisition.process.manager import (
        AcquisitionProcessManager,
    )

    acquisition_process_manager = AcquisitionProcessManager(
        instance_name=instance_name,
    )
    acquisition_process_manager.create_process(
        acquisition_request=acq_request,
        acquisition_paths=acquisition_paths,
    )
    # =====================
    acquisition_process_manager.get_status()
    acquisition_process_manager.get_acquisition_uuid()
    acquisition_process_manager.start_preview()
    acquisition_process_manager.start_recording()
    acquisition_process_manager.stop_acquisition(
        acquisition_uuid=str(acquisition_process_manager.get_acquisition_uuid())
    )
    # =====================
    acquisition_process_manager.destroy_process()

    print("== EXITING ==")
    # TODO: main entrypoint for agent process
    #  - start API in Thread
    #  - import AcquisitionProcess to use from API commands
    # LOGIC: entrypoint like MSW keyboardinterrupt, api in thread, acq in process start/stop
    # TODO: implement pruning of log dir after each acquisition to only keep n log files
