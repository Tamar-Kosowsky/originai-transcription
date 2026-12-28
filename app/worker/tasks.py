import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from uuid import UUID

from app.core.config import Settings
from app.core.errors import ServiceError
from app.core.interfaces import StorageBackend, Transcriber, Transcript
from app.core.logging import configure_logging
from app.db.jobs import JobStore
from app.db.queue import create_queue
from app.db.session import create_engine
from app.services.media import prepare_audio
from app.services.storage import LocalStorage
from app.services.transcriber import WhisperTranscriber

logger = logging.getLogger("app.worker.tasks")


@dataclass
class Worker:
    settings: Settings
    store: JobStore
    storage: StorageBackend
    transcriber: Transcriber

    async def process(self, job_id: UUID) -> None:
        job = await self.store.claim(job_id)
        if job is None:
            return
        source = self.storage.path(job_id)
        wav = source.with_suffix(".wav")
        fields: dict[str, str | float] = {"job_id": str(job_id)}
        error: ServiceError | None = None
        result: Transcript | None = None
        started = monotonic()
        try:
            if job.profile != self.settings.transcription_profile:
                raise ServiceError(
                    "worker_configuration_changed",
                    "The worker settings changed. Upload the file again.",
                )
            duration = await asyncio.to_thread(
                prepare_audio,
                source,
                wav,
                self.settings.max_duration_seconds,
                self.settings.media_timeout_seconds,
            )
            inference_started = monotonic()
            fields["audio_seconds"] = duration
            fields["decode_seconds"] = round(inference_started - started, 4)
            try:
                result = await asyncio.to_thread(
                    self.transcriber.transcribe, wav, duration, job.initial_prompt
                )
            finally:
                done = monotonic()
                fields["inference_seconds"] = round(done - inference_started, 4)
                fields["rtf"] = round((done - started) / duration, 4)
        except ServiceError as problem:
            error = problem
        except Exception as problem:
            fields["error_type"] = type(problem).__name__
            error = ServiceError("processing_failed", "The service could not transcribe this file.")
        finally:
            await self.remove_wav(wav, fields)
        await self.store.finish(job_id, result, error)
        try:
            await asyncio.to_thread(self.storage.remove, job_id)
        except OSError as problem:
            logger.warning(
                "media_cleanup_failed",
                extra={
                    "fields": {
                        "job_id": str(job_id),
                        "error_type": type(problem).__name__,
                    }
                },
            )
        fields["status"] = "failed" if error else "succeeded"
        if error:
            fields["error_code"] = error.code
        logger.info("job_finished", extra={"fields": fields})

    @staticmethod
    async def remove_wav(wav: Path, fields: dict[str, str | float]) -> None:
        try:
            await asyncio.to_thread(wav.unlink, True)
        except OSError as error:
            logger.warning(
                "wav_cleanup_failed",
                extra={
                    "fields": {
                        "job_id": fields["job_id"],
                        "error_type": type(error).__name__,
                    }
                },
            )


async def run() -> None:
    settings = Settings()
    configure_logging()
    engine = create_engine(settings)
    queue = create_queue(settings)
    try:
        started = monotonic()
        transcriber = await asyncio.to_thread(WhisperTranscriber, settings)
        logger.info(
            "model_loaded",
            extra={
                "fields": {
                    "model_id": settings.whisper_model_id,
                    "load_seconds": round(monotonic() - started, 3),
                }
            },
        )
        worker = Worker(
            settings,
            JobStore(engine, queue, settings.result_ttl_seconds),
            LocalStorage(settings.media_directory),
            transcriber,
        )

        @queue.task(name="transcribe")
        async def process_job(job_id: str) -> None:
            await worker.process(UUID(job_id))

        async with queue.open_async():
            await queue.run_worker_async(concurrency=1, delete_jobs="successful")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(run())
