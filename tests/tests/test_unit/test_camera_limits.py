"""Frame-rate limits and timestamp saving, with picamera2/libcamera stubbed out."""

import importlib
import sys
import types

import numpy as np
import pytest

from rpi_camera_ensemble.config.camera.picamera2_impl import (
    Picamera2Params,
    Picamera2StreamParams,
)

STUBS = ("libcamera", "picamera2", "picamera2.encoders", "picamera2.outputs")


@pytest.fixture
def picamera_modules(monkeypatch):
    """Import the picamera2-backed modules against minimal stand-ins."""

    class H264Encoder:
        def __init__(self, *args, **kwargs):
            pass

    stubs = {name: types.ModuleType(name) for name in STUBS}
    stubs["libcamera"].Transform = object
    stubs["picamera2"].Picamera2 = object
    stubs["picamera2.encoders"].H264Encoder = H264Encoder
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
    yield modules
    for name in names:
        sys.modules.pop(name, None)


def test_framerate_has_no_fixed_cap():
    assert Picamera2Params(framerate=200).framerate == 200
    assert Picamera2StreamParams(max_framerate=200).max_framerate == 200


class FakeCamera:
    def __init__(self, min_frame_us):
        self.camera_controls = {"FrameDurationLimits": (min_frame_us, 1_000_000, 0)}
        self.sensor_modes = [
            {"size": (640, 480), "bit_depth": 10, "fps": 200.0},
            {"size": (1640, 1232), "bit_depth": 10, "fps": 41.8},
        ]


def test_framerate_checked_against_configured_mode(picamera_modules):
    _, impl = picamera_modules
    impl.check_framerate(FakeCamera(5_000), 200, (640, 480))  # mode allows 200 fps
    with pytest.raises(ValueError, match=r"at most 41\.7 fps.*640x480 10-bit"):
        impl.check_framerate(FakeCamera(24_000), 200, (1280, 960))


def test_timestamps_saved_once_and_not_at_shutdown(
    picamera_modules, tmp_path, monkeypatch
):
    encoder_mod, _ = picamera_modules
    path = tmp_path / "x.ttl_out.npz"
    enc = encoder_mod.TimestampH264Encoder(timestamp_save_path=path, chunk_frames=10)
    enc.save_timestamps()
    saved = path.stat().st_mtime_ns
    calls = []
    monkeypatch.setattr(enc, "save_timestamps", lambda *a: calls.append(a))
    enc.__del__()
    assert not calls and path.stat().st_mtime_ns == saved

    other = encoder_mod.TimestampH264Encoder(
        timestamp_save_path=tmp_path / "y.npz", chunk_frames=10
    )
    monkeypatch.setattr(sys, "is_finalizing", lambda: True)
    other.__del__()
    assert not (tmp_path / "y.npz").exists()
    monkeypatch.setattr(sys, "is_finalizing", lambda: False)
    other.__del__()  # not saved by stop: the destructor still saves it
    assert np.load(tmp_path / "y.npz")["sensor_ts"].shape == (0,)


def test_timestamps_saved_when_stop_recording_fails(picamera_modules, tmp_path):
    encoder_mod, impl = picamera_modules

    class DeadCamera:
        def stop_recording(self):
            raise RuntimeError("camera thread died")

    cam = impl.Picamera2Impl.__new__(impl.Picamera2Impl)
    cam.camera = DeadCamera()
    cam.encoder = encoder_mod.TimestampH264Encoder(
        timestamp_save_path=tmp_path / "v.ttl_out.npz", chunk_frames=10
    )
    with pytest.raises(RuntimeError, match="camera thread died"):
        cam._stop_impl()
    assert (tmp_path / "v.ttl_out.npz").exists()


def test_encoder_tracks_sticky_gaps(picamera_modules):
    encoder_mod, _ = picamera_modules
    enc = encoder_mod.TimestampH264Encoder(framerate=200, chunk_frames=100)
    ts = [0, 5_000_000, 10_000_000, 60_000_000, 65_000_000]  # one 50 ms gap
    for t in ts:
        enc._track_gap(t)
    assert enc.gaps == 1 and enc.frames_missed == 9
    assert enc.max_gap_ns == 50_000_000


class FakeRequest:
    def __init__(self, sensor_ts):
        self.sensor_ts = sensor_ts

    def get_metadata(self):
        return {"SensorTimestamp": self.sensor_ts}


def test_timestamp_buffer_grows_past_its_first_chunk(picamera_modules, tmp_path):
    encoder_mod, _ = picamera_modules
    enc = encoder_mod.TimestampH264Encoder(
        timestamp_save_path=tmp_path / "g.npz", chunk_frames=4
    )
    for i in range(10):
        enc._store_timestamp(FakeRequest(i * 5_000_000))
    assert enc.frame_count == 10 and len(enc._chunks) == 3
    enc.save_timestamps()
    saved = np.load(tmp_path / "g.npz")
    assert saved["sensor_ts"].tolist() == [i * 5_000_000 for i in range(10)]
    assert (np.diff(saved["monotonic_ts"]) >= 0).all()


def test_frames_counted_when_buffer_cannot_grow(picamera_modules, monkeypatch, caplog):
    encoder_mod, _ = picamera_modules
    enc = encoder_mod.TimestampH264Encoder(chunk_frames=2)

    def no_memory(*args, **kwargs):
        raise MemoryError

    monkeypatch.setattr(encoder_mod.np, "empty", no_memory)
    for i in range(5):
        enc._store_timestamp(FakeRequest(i))
        if enc._prefetch is not None:
            enc._prefetch.join()
    assert enc.frame_count == 2 and enc.frames_not_stored == 3
    assert enc.last_monotonic_ns is not None
    assert "No memory for more frame timestamps" in caplog.text
    assert enc.get_timestamps().shape == (2, 2)
    assert "3 frames have no timestamp row" in caplog.text


def test_next_chunk_is_prepared_off_the_camera_thread(picamera_modules, monkeypatch):
    encoder_mod, _ = picamera_modules
    enc = encoder_mod.TimestampH264Encoder(chunk_frames=4)
    threads = []
    new_chunk = enc._new_chunk

    def recording_new_chunk():
        threads.append(encoder_mod.threading.current_thread().name)
        return new_chunk()

    monkeypatch.setattr(enc, "_new_chunk", recording_new_chunk)
    for i in range(2):  # half of the first chunk: the next one is prepared
        enc._store_timestamp(FakeRequest(i))
    enc._prefetch.join()
    spare = enc._spare
    assert spare is not None and (spare == -1).all()
    assert threads == ["timestamp-chunk"]

    for i in range(2, 5):  # crossing the boundary swaps the spare in
        enc._store_timestamp(FakeRequest(i))
    assert enc._chunks[1] is spare and enc._spare is None
    enc._prefetch.join()
    assert threads == ["timestamp-chunk"]  # nothing allocated on the camera thread
    assert enc.get_timestamps()[:, 0].tolist() == [0, 1, 2, 3, 4]


def test_boundary_allocates_when_no_chunk_is_ready(picamera_modules, monkeypatch):
    encoder_mod, _ = picamera_modules
    enc = encoder_mod.TimestampH264Encoder(chunk_frames=4)
    monkeypatch.setattr(enc, "_start_prefetch", lambda: None)
    for i in range(9):
        enc._store_timestamp(FakeRequest(i))
    assert len(enc._chunks) == 3 and enc.frame_count == 9
    assert enc.get_timestamps()[:, 0].tolist() == list(range(9))


def test_rows_since_reads_across_chunks(picamera_modules):
    encoder_mod, _ = picamera_modules
    enc = encoder_mod.TimestampH264Encoder(chunk_frames=3)
    for i in range(8):
        enc._store_timestamp(FakeRequest(i))
    rows = enc.rows_since(2)
    assert rows[:, 0].tolist() == [2, 3, 4, 5, 6, 7]
    assert len(enc.rows_since(8)) == 0


def test_encoder_writes_the_frame_rate_into_the_stream(picamera_modules):
    # Without it the Pi encoder assumes 30 fps and the bitrate never limits the stream.
    _, impl = picamera_modules
    settings = Picamera2Params(framerate=100)
    kwargs = impl.encoder_kwargs(settings)
    assert kwargs["enable_sps_framerate"] is True
    assert kwargs["framerate"] == 100
    assert kwargs["bitrate"] == settings.encoder_params.bitrate


class V4L2StyleEncoder:  # picamera2 H264Encoder on a Pi 4
    def __init__(
        self,
        bitrate=None,
        repeat=True,
        iperiod=None,
        framerate=None,
        enable_sps_framerate=False,
        qp=None,
        profile=None,
    ):
        pass


class LibavStyleEncoder:  # picamera2 LibavH264Encoder, H264Encoder on a Pi 5
    def __init__(
        self, bitrate=None, repeat=True, iperiod=30, framerate=30, qp=None, profile=None
    ):
        pass


@pytest.mark.parametrize(
    ("encoder_cls", "sps"), [(V4L2StyleEncoder, True), (LibavStyleEncoder, False)]
)
def test_sps_framerate_only_where_the_encoder_takes_it(
    picamera_modules, encoder_cls, sps
):
    _, impl = picamera_modules
    settings = Picamera2Params(framerate=100)
    kwargs = impl.encoder_kwargs(settings, encoder_cls)
    assert ("enable_sps_framerate" in kwargs) is sps
    assert kwargs["framerate"] == 100
    encoder_cls(**kwargs)  # the encoder accepts every argument


@pytest.mark.parametrize(
    ("camera_fps", "skip"), [(120, 6), (100, 5), (90, 5), (30, 2), (20, 1), (10, 1)]
)
def test_preview_encodes_at_most_its_max_framerate(picamera_modules, camera_fps, skip):
    _, impl = picamera_modules
    assert impl.preview_frame_skip(camera_fps, 20) == skip
    assert camera_fps / skip <= 20


class PreviewCamera:
    def __init__(self):
        self.recordings = []

    def start_recording(self, encoder, output, name):
        self.recordings.append((encoder, name))


def _preview_cam(impl, enabled):
    cam = impl.Picamera2Impl.__new__(impl.Picamera2Impl)
    cam.camera = PreviewCamera()
    cam.status = None
    cam.config = types.SimpleNamespace(
        picamera2=Picamera2Params(
            framerate=120, preview_stream=Picamera2StreamParams(max_framerate=20)
        ),
        preview_stream_enabled=enabled,
    )
    return cam


def test_disabled_preview_still_starts(picamera_modules):
    # The run needs the preview step (warm-up, auto exposure), not the stream.
    _, impl = picamera_modules
    cam = _preview_cam(impl, enabled=False)
    assert cam._start_preview_impl() is True
    assert cam.camera.recordings == []


def test_preview_encoder_skips_frames_and_server_gets_the_cap(
    picamera_modules, monkeypatch
):
    _, impl = picamera_modules
    servers = []

    class Server:
        def __init__(self, address, handler, streaming_output, stream_config):
            servers.append(stream_config)

        def serve_forever(self):
            pass

    class Jpeg:
        def __init__(self, q):
            self.frame_skip_count = 1

    monkeypatch.setattr(impl, "StreamingServer", Server)
    monkeypatch.setattr(impl, "JpegEncoder", Jpeg)
    monkeypatch.setattr(impl, "FileOutput", lambda out: out)
    cam = _preview_cam(impl, enabled=True)
    assert cam._start_preview_impl() is True
    assert servers == [{"endpoint": "/stream.mjpg", "max_framerate": 20}]
    ((encoder, name),) = cam.camera.recordings
    assert name == "lores" and encoder.frame_skip_count == 6


def test_stream_handler_sends_at_most_max_framerate(monkeypatch):
    from rpi_camera_ensemble.acquisition.camera import picamera2_streaming as ps

    clock = {"t": 1000.0}
    frames = {"n": 0}

    class Condition:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def wait(self):
            if frames["n"] == 120:  # one second at 120 fps
                raise StopIteration
            frames["n"] += 1
            clock["t"] += 1 / 120

    handler = ps.StreamingHandler.__new__(ps.StreamingHandler)
    handler.path = "/stream.mjpg"
    handler.stream_config = {"endpoint": "/stream.mjpg", "max_framerate": 20}
    handler.streaming_output = types.SimpleNamespace(condition=Condition(), frame=b"j")
    sent = []
    handler.wfile = types.SimpleNamespace(write=sent.append)
    for name in ("send_response", "send_header", "end_headers"):
        monkeypatch.setattr(handler, name, lambda *a: None, raising=False)
    monkeypatch.setattr(ps.time, "time", lambda: clock["t"])
    handler.do_GET()
    assert 19 <= sent.count(b"j") <= 20
