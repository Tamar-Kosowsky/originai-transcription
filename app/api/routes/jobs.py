from typing import cast
from uuid import UUID

from fastapi import APIRouter, Request, Response

from app.api.schemas import ErrorResponse, JobAccepted, JobResponse, JobStatus
from app.api.uploads import read_upload
from app.core.config import Settings
from app.core.errors import ServiceError
from app.services.jobs import JobService

router = APIRouter(prefix="/api/v1/jobs", tags=["transcriptions"])


@router.post(
    "",
    response_model=JobAccepted,
    status_code=202,
    responses={
        200: {"model": JobAccepted},
        400: {"model": ErrorResponse},
        408: {"model": ErrorResponse},
        413: {"model": ErrorResponse},
        415: {"model": ErrorResponse},
        503: {"model": ErrorResponse},
    },
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": ["file"],
                        "properties": {
                            "file": {"type": "string", "format": "binary"},
                            "initial_prompt": {"type": "string", "maxLength": 1024},
                        },
                    },
                }
            },
        }
    },
)
async def create_job(request: Request, response: Response) -> JobAccepted:
    settings: Settings = request.app.state.settings
    jobs: JobService = request.app.state.jobs
    slots = request.app.state.upload_slots
    if slots.locked():
        raise ServiceError("uploads_busy", "Too many uploads. Try again in a few seconds.", 503)
    async with slots:
        async with read_upload(
            request, settings.max_upload_bytes, settings.upload_timeout_seconds
        ) as (chunks, prompt):
            job = await jobs.submit(chunks, prompt)

    status_url = str(request.url_for("get_job", job_id=str(job.job_id)).path)
    response.status_code = 200 if job.status == "succeeded" else 202
    response.headers["Location"] = status_url
    return JobAccepted(job_id=job.job_id, status=cast(JobStatus, job.status), status_url=status_url)


@router.get("/{job_id}", response_model=JobResponse, responses={404: {"model": ErrorResponse}})
async def get_job(job_id: UUID, request: Request) -> JobResponse:
    jobs: JobService = request.app.state.jobs
    return JobResponse.model_validate(await jobs.get(job_id))
