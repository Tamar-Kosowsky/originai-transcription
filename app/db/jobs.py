from collections.abc import Iterable
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from uuid import UUID

from procrastinate import App
from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.core.errors import ServiceError
from app.core.interfaces import Transcript
from app.db.models import Job
from app.db.queue import enqueue

ACTIVE = ("queued", "running")


class JobStore:
    def __init__(self, engine: AsyncEngine, queue: App, ttl: int) -> None:
        self.session = async_sessionmaker(engine, expire_on_commit=False)
        self.queue = queue
        self.ttl = ttl

    async def admit(self, job: Job, limit: int) -> Job:
        async with self.session.begin() as session:
            await session.execute(text("SELECT pg_advisory_xact_lock(31789261)"))
            cached = await session.scalar(
                select(Job)
                .where(
                    Job.fingerprint == job.fingerprint,
                    or_(
                        Job.status.in_(ACTIVE),
                        (Job.status == "succeeded") & (Job.expires_at > func.now()),
                    ),
                )
                .order_by(Job.created_at.desc())
                .limit(1)
            )
            if cached:
                return cached
            active_count = await session.scalar(
                select(func.count()).select_from(Job).where(Job.status.in_(ACTIVE))
            )
            if active_count is not None and active_count >= limit:
                raise ServiceError(
                    "queue_full", "The queue is full. Try again in a few seconds.", 503
                )
            session.add(job)
            await session.flush()
            await enqueue(self.queue, await session.connection(), job.job_id)
        return job

    async def get(self, job_id: UUID) -> Job | None:
        async with self.session() as session:
            matches = await session.scalars(
                select(Job).where(
                    Job.job_id == job_id,
                    or_(Job.expires_at.is_(None), Job.expires_at > func.now()),
                )
            )
            return matches.one_or_none()

    async def claim(self, job_id: UUID) -> Job | None:
        async with self.session.begin() as session:
            return await session.scalar(
                update(Job)
                .where(Job.job_id == job_id, Job.status == "queued")
                .values(status="running", updated_at=func.now())
                .returning(Job)
            )

    async def finish(
        self, job_id: UUID, result: Transcript | None, error: ServiceError | None
    ) -> None:
        expires_at = datetime.now(UTC) + timedelta(seconds=self.ttl)
        async with self.session.begin() as session:
            await session.execute(
                update(Job)
                .where(Job.job_id == job_id, Job.status == "running")
                .values(
                    status="failed" if error else "succeeded",
                    result=asdict(result) if result else None,
                    error_code=error.code if error else None,
                    error_message=error.message if error else None,
                    initial_prompt=None,
                    updated_at=func.now(),
                    expires_at=expires_at,
                )
            )

    async def purge(self, candidates: Iterable[UUID]) -> set[UUID]:
        async with self.session.begin() as session:
            await session.execute(delete(Job).where(Job.expires_at <= func.now()))
            active = await session.scalars(
                select(Job.job_id).where(Job.job_id.in_(candidates), Job.status.in_(ACTIVE))
            )
            return set(active)
