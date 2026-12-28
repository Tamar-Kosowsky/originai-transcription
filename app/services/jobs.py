import asyncio
import hashlib
import json
import logging
from collections.abc import AsyncIterator
from time import time
from uuid import UUID, uuid4

from app.core.config import Settings
from app.core.errors import ServiceError
from app.core.interfaces import StorageBackend
from app.db.jobs import JobStore
from app.db.models import Job
from app.services.media import validate_signature
from app.services.storage import LocalStorage

logger = logging.getLogger(__name__)


class JobService:
    def __init__(self, store: JobStore, storage: StorageBackend, settings: Settings) -> None:
        self.store = store
        self.storage = storage
        self.settings = settings

    async def submit(self, chunks: AsyncIterator[bytes], initial_prompt: str | None) -> Job:
        job_id = uuid4()
        stored = await self.storage.write(job_id, chunks, self.settings.max_upload_bytes)
        try:
            validate_signature(stored.header)
            prompt = (initial_prompt or "").strip() or self.settings.initial_prompt or None
            profile = self.settings.transcription_profile
            fingerprint = hashlib.sha256(json.dumps((stored.digest, prompt, profile)).encode())
            job = Job(
                job_id=job_id,
                status="queued",
                fingerprint=fingerprint.hexdigest(),
                initial_prompt=prompt,
                profile=profile,
            )
            # This global cap fits one small deployment. Production applies per-tenant quotas.
            admitted = await self.store.admit(job, self.settings.max_active_jobs)
        except ServiceError:
            await asyncio.to_thread(self.storage.remove, job_id)
            raise
        if admitted.job_id != job_id:
            await asyncio.to_thread(self.storage.remove, job_id)
        logger.info(
            "job_accepted",
            extra={"fields": {"job_id": str(admitted.job_id), "reused": admitted.job_id != job_id}},
        )
        return admitted

    async def get(self, job_id: UUID) -> Job:
        job = await self.store.get(job_id)
        if job is None:
            raise ServiceError("job_not_found", "This job does not exist or has expired.", 404)
        return job


def cleanup_candidates(storage: LocalStorage) -> tuple[set[UUID], list[UUID]]:
    cutoff = time() - 3600
    originals: set[UUID] = set()
    wavs: list[UUID] = []
    for path in storage.directory.iterdir():
        try:
            if path.stat().st_mtime > cutoff:
                continue
            job_id = UUID(path.stem)
        except (ValueError, FileNotFoundError):
            continue
        if path.suffix == ".part":
            path.unlink(missing_ok=True)
        elif path.suffix == ".media":
            originals.add(job_id)
        elif path.suffix == ".wav":
            wavs.append(job_id)
    return originals, wavs


async def cleanup_loop(store: JobStore, storage: LocalStorage) -> None:
    while True:
        try:
            originals, wavs = await asyncio.to_thread(cleanup_candidates, storage)
            active = await store.purge(originals.union(wavs))
            for job_id in originals - active:
                await asyncio.to_thread(storage.remove, job_id)
            for job_id in set(wavs) - active:
                await asyncio.to_thread(storage.path(job_id).with_suffix(".wav").unlink, True)
        except Exception as error:
            logger.warning("cleanup_failed", extra={"fields": {"error_type": type(error).__name__}})
        await asyncio.sleep(60)
