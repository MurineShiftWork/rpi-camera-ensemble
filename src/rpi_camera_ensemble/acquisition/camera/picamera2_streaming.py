import io
import socketserver
import threading
import time
from http import server


class StreamingOutput(io.BufferedIOBase):
    """Threading-safe streaming output buffer."""

    def __init__(self):
        self.frame = None
        self.condition = threading.Condition()

    def write(self, buf):
        with self.condition:
            self.frame = buf
            self.condition.notify_all()


class StreamingHandler(server.BaseHTTPRequestHandler):
    """HTTP handler for MJPEG streaming."""

    def __init__(
        self,
        *args,
        streaming_output: StreamingOutput | None = None,
        stream_config: dict | None = None,
        **kwargs,
    ):
        self.streaming_output = streaming_output
        self.stream_config = stream_config or {}
        super().__init__(*args, **kwargs)

    def log_message(self, format, *args):
        return  # Suppress HTTP logs

    def do_GET(self):
        stream_endpoint = self.stream_config.get("endpoint", "/stream.mjpg")
        max_framerate = self.stream_config.get("max_framerate", 20)
        # 10 % slack: frames the encoder already thins to max_framerate arrive with
        # jitter, and a strict check would drop every other one.
        frame_duration = 0.9 / max_framerate
        last_frame_sent = 0

        if self.path == stream_endpoint:
            self.send_response(200)
            self.send_header("Age", 0)
            self.send_header("Cache-Control", "no-cache, private")
            self.send_header("Pragma", "no-cache")
            self.send_header(
                "Content-Type", "multipart/x-mixed-replace; boundary=FRAME"
            )
            self.end_headers()
            try:
                while True:
                    with self.streaming_output.condition:
                        self.streaming_output.condition.wait()
                        frame = self.streaming_output.frame

                    now = time.time()
                    if now - last_frame_sent >= frame_duration:
                        self.wfile.write(b"--FRAME\r\n")
                        self.send_header("Content-Type", "image/jpeg")
                        self.send_header("Content-Length", len(frame))
                        self.end_headers()
                        self.wfile.write(frame)
                        self.wfile.write(b"\r\n")
                        last_frame_sent = now
            except Exception:
                pass
        else:
            self.send_error(404)


class StreamingServer(socketserver.ThreadingMixIn, server.HTTPServer):
    """Threading HTTP server for streaming."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: str,
        RequestHandlerClass: StreamingHandler,
        streaming_output: StreamingOutput,
        stream_config=None,
    ):
        self.streaming_output = streaming_output
        self.stream_config = stream_config
        super().__init__(
            server_address=server_address, RequestHandlerClass=RequestHandlerClass
        )

    def finish_request(self, request, client_address):
        self.RequestHandlerClass(
            request,
            client_address,
            self,
            streaming_output=self.streaming_output,
            stream_config=self.stream_config,
        )
