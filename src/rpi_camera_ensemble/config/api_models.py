from datetime import timedelta

from pydantic import BaseModel, Field


class DiskUsageResponse(BaseModel):
    total_gb: float
    used_gb: float
    free_gb: float


class AgentStatusResponse(BaseModel):
    instance_name: str
    uptime: timedelta | str
    disk_usage: DiskUsageResponse

    # status agent as dict of bool for each thread running
    status: dict[str, bool]  # FIXME: update this to health status
    # acquisition_running: bool


class AgentCapabilities(BaseModel):
    """What the agent's Pi offers, detected once at agent start."""

    # GPIO libraries importable for TTL ("lgpio", "pigpio")
    gpio_libraries: list[str] = Field(default_factory=list)
    # Camera sensors the kernel registered (e.g. "imx219"); empty if none or unknown
    camera_models: list[str] = Field(default_factory=list)
    # Board model from the device tree, e.g. "Raspberry Pi 5 Model B Rev 1.0"
    board_model: str | None = None
    # Optional API verbs this agent serves, e.g. "acquisition_selftest"; a client
    # calls one only when it is listed (older agents list none)
    features: list[str] = Field(default_factory=list)


class AgentInfoResponse(BaseModel):
    """Identity and API contract of an agent, read by the conductor at setup."""

    rce_version: str
    api_schema_version: int
    instance_name: str
    capabilities: AgentCapabilities = Field(default_factory=AgentCapabilities)


class AcquisitionInitResponse(BaseModel):
    success: bool = Field()
    error: str | None = Field(default=None)
    # Set on failure: wrong_state, uuid_mismatch, invalid_request,
    # acquisition_failed or insufficient_storage
    error_code: str | None = Field(default=None)


class AcquisitionStartPreviewResponse(BaseModel):
    success: bool = Field()
    error: str | None = Field(default=None)
    # Set on failure: wrong_state, uuid_mismatch, invalid_request,
    # acquisition_failed or insufficient_storage
    error_code: str | None = Field(default=None)


class AcquisitionStartRecordResponse(BaseModel):
    success: bool = Field()
    error: str | None = Field(default=None)
    # Set on failure: wrong_state, uuid_mismatch, invalid_request,
    # acquisition_failed or insufficient_storage
    error_code: str | None = Field(default=None)


class AcquisitionStopResponse(BaseModel):
    success: bool = Field()
    error: str | None = Field(default=None)
    # Set on failure: wrong_state, uuid_mismatch, invalid_request,
    # acquisition_failed or insufficient_storage
    error_code: str | None = Field(default=None)


class AcquisitionResetResponse(BaseModel):
    success: bool = Field()
    error: str | None = Field(default=None)
    # Set on failure: acquisition_failed (the process is still alive)
    error_code: str | None = Field(default=None)
