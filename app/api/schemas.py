from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

JobStatus = Literal["queued", "running", "succeeded", "failed"]


class SegmentResponse(BaseModel):
    start: float
    end: float
    text: str


class TranscriptResponse(BaseModel):
    text: str
    language: str
    language_probability: float | None
    duration_seconds: float
    segments: list[SegmentResponse]


class JobAccepted(BaseModel):
    job_id: UUID
    status: JobStatus
    status_url: str


class JobResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    job_id: UUID
    status: JobStatus
    created_at: datetime
    updated_at: datetime
    error_code: str | None
    error_message: str | None
    result: TranscriptResponse | None


class ErrorResponse(BaseModel):
    code: str
    message: str
