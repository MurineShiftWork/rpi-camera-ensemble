import multiprocessing as mp
import signal
import subprocess
import threading
import time
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path

from rpi_camera_ensemble import API_PREFIX, API_SCHEMA_VERSION, __version__, naming
from rpi_camera_ensemble.acquisition.process.manager import AcquisitionProcessManager
from rpi_camera_ensemble.agent.agent_api_interface import AgentAPIInterface
from rpi_camera_ensemble.agent.api_thread import AgentAPIThread
from rpi_camera_ensemble.agent.capabilities import detect_capabilities
from rpi_camera_ensemble.agent.maintenance_threads import (
    DEFAULT_LOG_LINES,
    MaintenanceLogCheck,
    log_files,
)
from rpi_camera_ensemble.config.acquisition import (
    AcquisitionPaths,
    AgentAcquisitionRequest,
)
from rpi_camera_ensemble.config.agent import AgentConfig
from rpi_camera_ensemble.config.api_models import (
    AgentInfoResponse,
    AgentStatusResponse,
)
from rpi_camera_ensemble.config.hardware import apply_hardware, resolve_gpiochip
from rpi_camera_ensemble.utils import get_data_dir_disk_usage, resolve_path
from rpi_camera_ensemble.utils.log import setup_logging_to_files

mp.set_start_method("spawn", force=True)


# Bits per second assumed when the encoder config sets no bitrate (encoder default).
DEFAULT_VIDEO_BITRATE = 10_000_000


class Agent:
    """Per-RPi process: hosts the FastAPI server and manages local camera acquisition.

    Instantiate with an ``AgentConfig`` then call ``run_forever()`` to start the
    HTTP API and block until a SIGTERM/SIGINT is received. Normally launched via
    the ``rce-agent run`` CLI command rather than imported directly.
    """

    def __init__(self, config: AgentConfig):
        self.config: AgentConfig = config
        self._maintenance_threads: list[threading.Thread] = []
        self._api_thread: threading.Thread | None = None
        self._shutdown_event = threading.Event()
        self._handling_signal = False

        # time created, so that can calculate uptime
        self._time_init = datetime.now()

        # Setup & initial checks
        self._logger = setup_logging_to_files(
            log_dir=self.config.log_dir,
            log_file_prefix=f"agent-{self.config.instance_name}",
            max_log_files=self.config.max_log_files,
            log_level=self.config.log_level,
        )
        self._ensure_dirs()
        self.capabilities = detect_capabilities()
        # Header GPIO chip number, found by label at start (None: not found)
        self.gpiochip: int | None = self._resolve_gpiochip()
        self.acquisition_process_mgr = AcquisitionProcessManager(
            instance_name=config.instance_name
        )
        self.agent_api_interface = AgentAPIInterface(agent=self)
        self._logger.info(f"Agent initialized at {self._time_init}")

    # Metadata
    @property
    def uptime(self) -> timedelta:
        """Uptime as timedelta"""
        return datetime.now() - self._time_init

    @property
    def info(self) -> AgentInfoResponse:
        """Version, API contract, name and capabilities of this agent."""
        return AgentInfoResponse(
            rce_version=__version__,
            api_schema_version=API_SCHEMA_VERSION,
            instance_name=self.config.instance_name,
            capabilities=self.capabilities,
        )

    @property
    def status(self) -> AgentStatusResponse:
        """Check threads are alive"""
        status_dict: dict[str, bool] = {}
        for th in self._maintenance_threads:
            status_dict[th.name] = th.is_alive()

        status_dict["api"] = self._api_thread.is_alive() if self._api_thread else False

        resp = AgentStatusResponse(
            instance_name=self.config.instance_name,
            uptime=self.uptime,
            disk_usage=get_data_dir_disk_usage(self.config.data_dir),
            # acquisition
            status=status_dict,
        )
        return resp

    def load_logs(self, limit: int = DEFAULT_LOG_LINES) -> dict[str, str]:
        """The last ``limit`` log lines, keyed by file name (newest file last).

        Reads the log files and their rotated backups from the newest backwards until
        ``limit`` lines are collected, so the reply stays small however large the log
        directory is.
        """
        log_dir = Path(self.config.log_dir)
        collected: list[tuple[str, list[str]]] = []
        remaining = max(0, limit)
        for log_file in reversed(log_files(log_dir)):
            if remaining == 0:
                break
            try:
                with log_file.open("r", errors="replace") as f:
                    tail = list(deque(f, maxlen=remaining))
            except FileNotFoundError:
                continue
            remaining -= len(tail)
            collected.append((log_file.relative_to(log_dir).as_posix(), tail))
        return {name: "".join(lines) for name, lines in reversed(collected)}

    def acquisition_dir(self, acquisition_path: str | Path) -> Path:
        """Resolved directory of an acquisition, checked to be inside ``data_dir``.

        Raises ``ValueError`` for a path that leaves ``data_dir``, also through a
        symlink.
        """
        data_dir = resolve_path(self.config.data_dir)
        target = (data_dir / acquisition_path).resolve(strict=False)
        if not target.is_relative_to(data_dir):
            raise ValueError(
                f"acquisition_path {str(acquisition_path)!r} resolves to {target}, "
                f"outside the agent data_dir {data_dir}"
            )
        return target

    def _resolve_gpiochip(self) -> int | None:
        """The chip number for ``hardware.gpiochip``; None (logged) if not found."""
        spec = self.config.hardware.gpiochip
        try:
            chip = resolve_gpiochip(spec)
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as e:
            self._logger.warning(f"GPIO chip {spec!r} not resolved: {e}")
            return None
        self._logger.info(f"GPIO chip {spec!r} is /dev/gpiochip{chip}")
        return chip

    def with_hardware(
        self, acquisition_request: AgentAcquisitionRequest
    ) -> AgentAcquisitionRequest:
        """The request with the camera config fields left to the agent filled in.

        Raises:
            ValueError, RuntimeError: a GPIO chip the config needs is not found.
        """
        camera_config = apply_hardware(
            acquisition_request.camera_config, self.config.hardware, self.gpiochip
        )
        return acquisition_request.model_copy(update={"camera_config": camera_config})

    def create_acquisition_paths(
        self,
        acquisition_path: str | Path,
        basename: str,
        acquisition_start_time: datetime | str | None = None,
    ) -> AcquisitionPaths:
        """Create acquisition paths; ``ValueError`` if outside ``data_dir``."""
        self.acquisition_dir(acquisition_path)
        paths = AcquisitionPaths(
            data_root=self.config.data_dir,
            acquisition_path=acquisition_path,
            basename=basename,
            instance_name=self.config.instance_name,
        )
        if acquisition_start_time is not None:
            if isinstance(acquisition_start_time, datetime):
                acquisition_start_time = naming.timestamp_str(acquisition_start_time)
            paths.timestamp = acquisition_start_time

        paths.ensure_dirs()

        return paths

    def has_sufficient_disk_space(
        self, acquisition_request: AgentAcquisitionRequest
    ) -> bool:
        """Check if there is sufficient disk space for the acquisition."""
        max_time_sec = acquisition_request.settings.max_recording_duration_sec
        # The H264 encoder holds the configured bitrate, so the video size is
        # bitrate x duration (the timestamp and TTL files are negligible).
        bitrate = (
            acquisition_request.camera_config.get_camera_params().encoder_params.bitrate
            or DEFAULT_VIDEO_BITRATE
        )
        video_size = (bitrate / 8 * max_time_sec) / 1024**3

        # disk usage
        disk_usage = get_data_dir_disk_usage(data_dir=self.config.data_dir)

        video_size_margin = 1.2
        test_result = disk_usage.free_gb > video_size * video_size_margin
        self._logger.info(
            f"{'E' if test_result else 'Not e'}nough space left "
            f"({disk_usage.free_gb:.2f}) GB for acquisition on "
            f"{self.config.instance_name}. "
            f"Require at least {video_size * video_size_margin:.2f} GB."
        )
        return test_result

    def _ensure_dirs(self):
        dirs = {
            "data_dir": self.config.data_dir,
            "log_dir": self.config.log_dir,
        }

        missing = [name for name, path in dirs.items() if path is None]
        if missing:
            raise RuntimeError(
                f"Configuration missing required directories: {', '.join(missing)}"
            )

        for name, path in dirs.items():
            try:
                Path(path).mkdir(parents=True, exist_ok=True)
            except Exception as e:
                raise RuntimeError(
                    f"Failed to create directory for {name} (`{path}`): {e}"
                ) from e

    def start(self) -> None:
        """Start the Agent logic: API & other tasks"""
        signal.signal(signal.SIGTERM, self._handle_signal)
        signal.signal(signal.SIGINT, self._handle_signal)

        # Log maintenance thread
        maintenance_log_check = MaintenanceLogCheck(
            log_dir=self.config.log_dir,
            max_dir_size_bytes=self.config.max_log_dir_size,
            check_interval=self.config.log_check_interval,
            shutdown_event=self._shutdown_event,
            logger=self._logger,
        )
        maintenance_log_check.start()
        self._maintenance_threads.append(maintenance_log_check)

        # API
        api_token = self.config.resolved_api_token()
        if api_token is None:
            self._logger.warning(
                "No API token configured (api_token or RCE_API_TOKEN): the agent "
                "API accepts commands from any host that can reach it"
            )
        self._api_thread = AgentAPIThread(
            instance_name=self.config.instance_name,
            host=self.config.api_host,
            port=self.config.api_port,
            log_level=self.config.log_level,
            api_prefix=API_PREFIX,
            debug=self.config.debug,
            state={
                # Exposes Agent via interface class -> used by `get_agent_interface`
                "agent_interface": self.agent_api_interface,
                # Bearer token checked by `require_token`; None leaves the API open
                "api_token": api_token,
            },
        )
        self._api_thread.start()
        self._logger.info(
            f"API server started on {self.config.api_host}:{self.config.api_port}"
        )

    def _handle_signal(self, signum: int, frame) -> None:
        """Stop a running acquisition properly, then shut the agent down.

        Note:
            The acquisition is sent a regular stop with its own UUID, so the video
            is finalised and the timing files are saved, before the process is
            destroyed. The stop and destroy budgets of the process manager together
            stay below the unit's `TimeoutStopSec`, after which systemd kills the
            whole unit. A second signal while this runs is ignored.
        """
        if self._handling_signal:
            self._logger.warning(f"Received signal {signum} again, still stopping")
            return
        self._handling_signal = True
        self._logger.info(f"Received signal {signum}, shutting down...")
        mgr = self.acquisition_process_mgr
        try:
            if mgr.is_running:
                acquisition_uuid = mgr.get_acquisition_uuid()
                if acquisition_uuid is not None:
                    success, error = mgr.stop_acquisition(
                        acquisition_uuid, reason="shutdown"
                    )
                    self._logger.info(
                        f"Acquisition stopped on shutdown (success={success}, "
                        f"error={error})"
                    )
            mgr.destroy_process()
        except Exception:  # noqa: BLE001
            self._logger.exception("Acquisition not stopped cleanly on shutdown")
        finally:
            self._shutdown_event.set()

    def run_forever(self) -> None:
        """Main loop"""
        self.start()
        while not self._shutdown_event.is_set():
            time.sleep(1)
        self._logger.info("Shutdown complete")
