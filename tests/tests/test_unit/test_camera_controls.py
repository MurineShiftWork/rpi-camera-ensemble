"""Manual image controls, the record of the controls in use, and the freeze."""

import importlib
import sys
import types

import numpy as np
import pytest

from rpi_camera_ensemble.config.camera.picamera2_impl import (
    Picamera2Controls,
    Picamera2Params,
)

STUBS = ("libcamera", "picamera2", "picamera2.encoders", "picamera2.outputs")


@pytest.fixture
def impl(monkeypatch):
    """The picamera2 camera module, imported against minimal stand-ins."""
    stubs = {name: types.ModuleType(name) for name in STUBS}
    stubs["libcamera"].Transform = object
    stubs["picamera2"].Picamera2 = object
    stubs["picamera2.encoders"].H264Encoder = object
    stubs["picamera2.encoders"].JpegEncoder = object
    stubs["picamera2.outputs"].FileOutput = object
    for name, module in stubs.items():
        monkeypatch.setitem(sys.modules, name, module)
    names = [
        "rpi_camera_ensemble.acquisition.camera.picamera2_encoder",
        "rpi_camera_ensemble.acquisition.camera.picamera2_impl",
    ]
    for name in names:
        monkeypatch.delitem(sys.modules, name, raising=False)
    modules = [importlib.import_module(n) for n in names]
    yield modules[-1]
    for name in names:
        sys.modules.pop(name, None)


FRAME = {
    "ExposureTime": np.int32(4123),
    "AnalogueGain": 7.5,
    "DigitalGain": 1.02,
    "ColourGains": (1.4, 2.1),
    "Lux": 3.2,
    "SensorTimestamp": 123,
}


def test_unset_manual_controls_stay_off_the_wire():
    assert "ExposureTime" not in Picamera2Controls().model_dump(mode="json")
    dumped = Picamera2Controls(ExposureTime=7000, Contrast=2.0).model_dump()
    assert dumped["ExposureTime"] == 7000
    assert dumped["Contrast"] == 2.0
    assert "AnalogueGain" not in dumped


def test_exposure_must_fit_one_frame():
    assert Picamera2Params(framerate=120, controls={"ExposureTime": 8000})
    with pytest.raises(ValueError, match="longer than one frame"):
        Picamera2Params(framerate=120, controls={"ExposureTime": 9000})


def test_frame_metadata_record_keeps_image_settings_only(impl):
    record = impl.recorded_frame_metadata(FRAME)
    assert record == {
        "ExposureTime": 4123,
        "AnalogueGain": 7.5,
        "DigitalGain": 1.02,
        "ColourGains": [1.4, 2.1],
        "Lux": 3.2,
    }
    assert type(record["ExposureTime"]) is int


def test_freeze_holds_the_last_frame_values(impl):
    held = impl.freeze_controls(FRAME, Picamera2Controls().model_dump())
    assert held == {
        "AeEnable": False,
        "AwbEnable": False,
        "ExposureTime": 4123,
        "AnalogueGain": 7.5,
        "ColourGains": (1.4, 2.1),
    }


def test_freeze_keeps_configured_values(impl):
    configured = Picamera2Controls(ExposureTime=8000, AnalogueGain=2.0).model_dump()
    held = impl.freeze_controls(FRAME, configured)
    assert held["ExposureTime"] == 8000
    assert held["AnalogueGain"] == 2.0
