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


class AcquisitionInitResponse(BaseModel):
    success: bool = Field()
    error: str | None = Field(default=None)


class AcquisitionStartPreviewResponse(BaseModel):
    success: bool = Field()
    error: str | None = Field(default=None)


class AcquisitionStartRecordResponse(BaseModel):
    success: bool = Field()
    error: str | None = Field(default=None)


class AcquisitionStopResponse(BaseModel):
    success: bool = Field()
    error: str | None = Field(default=None)
