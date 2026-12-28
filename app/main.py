import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from procrastinate.exceptions import ProcrastinateException
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.base import RequestResponseEndpoint

from app.api.routes import health, jobs
from app.core.config import Settings
from app.core.errors import ServiceError
from app.core.logging import configure_logging
from app.db.jobs import JobStore
from app.db.queue import create_queue, initialize_queue
from app.db.session import create_engine, initialize_jobs
from app.services.jobs import JobService, cleanup_loop
from app.services.storage import LocalStorage

logger = logging.getLogger(__name__)


def create_app(configuration: Settings | None = None) -> FastAPI:
    settings = configuration or Settings()

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        configure_logging()
        engine = create_engine(settings)
        try:
            storage = LocalStorage(settings.media_directory)
            queue = create_queue(settings)
            await initialize_jobs(engine)
            async with queue.open_async():
                await initialize_queue(engine, queue)
                store = JobStore(engine, queue, settings.result_ttl_seconds)
                application.state.engine = engine
                application.state.jobs = JobService(store, storage, settings)
                cleanup = asyncio.create_task(cleanup_loop(store, storage))
                try:
                    yield
                finally:
                    cleanup.cancel()
                    with suppress(asyncio.CancelledError):
                        await cleanup
        finally:
            await engine.dispose()

    application = FastAPI(title="OriginAI Transcription", version="1.0.0", lifespan=lifespan)
    application.state.settings = settings
    application.state.upload_slots = asyncio.Semaphore(settings.max_active_jobs)
    application.include_router(jobs.router)
    application.include_router(health.router)

    @application.middleware("http")
    async def private_results(request: Request, call_next: RequestResponseEndpoint) -> Response:
        response = await call_next(request)
        if request.url.path.startswith("/api/v1/jobs"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @application.exception_handler(ServiceError)
    async def known_error(request: Request, error: ServiceError) -> JSONResponse:
        retry = {"Retry-After": "10"} if error.status == 503 else None
        return JSONResponse(
            {"code": error.code, "message": error.message},
            status_code=error.status,
            headers=retry,
        )

    @application.exception_handler(SQLAlchemyError)
    @application.exception_handler(ProcrastinateException)
    async def dependency_error(request: Request, error: Exception) -> JSONResponse:
        logger.error("dependency_failed", extra={"fields": {"error_type": type(error).__name__}})
        return JSONResponse(
            {"code": "service_unavailable", "message": "The service is busy. Try again shortly."},
            status_code=503,
            headers={"Retry-After": "10"},
        )

    @application.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(Path(__file__).parent / "static" / "index.html")

    return application


app = create_app()
