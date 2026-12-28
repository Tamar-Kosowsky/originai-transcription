import asyncio
import os
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url

from app.core.config import Settings
from app.core.errors import ServiceError
from app.core.interfaces import Segment, Transcript
from app.db import jobs as jobs_module
from app.db.jobs import JobStore
from app.db.models import Job
from app.db.queue import create_queue
from app.main import create_app
from app.services.storage import LocalStorage
from app.worker.tasks import Worker
from tests.conftest import wav_bytes

pytestmark = pytest.mark.integration


@pytest.fixture
async def running_api(tmp_path: Path) -> AsyncIterator[tuple[AsyncClient, JobStore, Settings]]:
    database_url = os.getenv("TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set TEST_DATABASE_URL to a dedicated PostgreSQL test database.")
    assert (make_url(database_url).database or "").endswith("_test")
    settings = Settings(database_url=database_url, media_directory=tmp_path)
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        async with app.state.engine.begin() as connection:
            await connection.execute(
                text("TRUNCATE transcription_jobs, procrastinate_jobs CASCADE")
            )
        async with create_queue(settings).open_async() as queue:
            store = JobStore(app.state.engine, queue, settings.result_ttl_seconds)
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                yield client, store, settings


async def test_atomic_enqueue_rollback(running_api, monkeypatch: pytest.MonkeyPatch) -> None:
    _, store, settings = running_api
    real_enqueue = jobs_module.enqueue

    async def enqueue_then_abort(*args):
        await real_enqueue(*args)
        raise RuntimeError("rollback after real enqueue")

    monkeypatch.setattr(jobs_module, "enqueue", enqueue_then_abort)
    job = Job(
        job_id=uuid4(),
        status="queued",
        fingerprint="abc",
        profile=settings.transcription_profile,
    )
    with pytest.raises(RuntimeError, match="rollback after real enqueue"):
        await store.admit(job, limit=3)
    async with store.session() as session:
        assert await session.scalar(select(func.count()).select_from(Job)) == 0
        assert await session.scalar(text("SELECT count(*) FROM procrastinate_jobs")) == 0


class StubTranscriber:
    def transcribe(self, wav: Path, duration: float, prompt: str | None) -> Transcript:
        assert wav.is_file()
        assert prompt == "OriginAI"
        return Transcript("OriginAI", "en", 0.9, duration, [Segment(0, duration, "OriginAI")])


class SilenceTranscriber:
    def transcribe(self, wav: Path, duration: float, prompt: str | None) -> Transcript:
        raise ServiceError("empty_speech", "No speech was detected.")


async def test_concurrent_dedup_backpressure_status_and_cleanup(running_api) -> None:
    client, store, settings = running_api
    storage = LocalStorage(settings.media_directory)
    audio = wav_bytes()

    async def submit(prompt: str):
        return await client.post(
            "/api/v1/jobs",
            files={"file": ("voice.wav", audio)},
            data={"initial_prompt": prompt},
        )

    first, duplicate = await asyncio.gather(submit("OriginAI"), submit("OriginAI"))
    assert first.status_code == duplicate.status_code == 202
    assert first.json()["job_id"] == duplicate.json()["job_id"]
    status_url = first.headers["location"]
    assert (await client.get(status_url)).json()["status"] == "queued"
    silence = await submit("a new prompt")
    assert silence.status_code == 202
    assert silence.json()["job_id"] != first.json()["job_id"]
    assert (await submit("third job")).status_code == 202
    blocked = await submit("fourth job")
    assert blocked.status_code == 503 and blocked.headers["retry-after"] == "10"
    assert len(list(settings.media_directory.glob("*.media"))) == 3
    async with store.session() as session:
        assert await session.scalar(text("SELECT count(*) FROM procrastinate_jobs")) == 3

    first_id = UUID(first.json()["job_id"])
    await Worker(settings, store, storage, StubTranscriber()).process(first_id)
    result = (await client.get(status_url)).json()
    assert result["status"] == "succeeded"
    assert result["result"]["text"] == "OriginAI"
    cached = await submit("OriginAI")
    assert cached.status_code == 200 and cached.json()["job_id"] == str(first_id)
    assert not storage.path(first_id).exists()

    silence_id = UUID(silence.json()["job_id"])
    await Worker(settings, store, storage, SilenceTranscriber()).process(silence_id)
    failed = (await client.get(silence.headers["location"])).json()
    assert failed["status"] == "failed" and failed["error_code"] == "empty_speech"
    assert not storage.path(silence_id).exists()
    assert list(settings.media_directory.glob("*.wav")) == []
    assert (await client.get(f"/api/v1/jobs/{uuid4()}")).status_code == 404
