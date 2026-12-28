from typing import cast
from uuid import UUID

import procrastinate
from psycopg import AsyncConnection
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection as SQLConnection
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings


def create_queue(settings: Settings) -> procrastinate.App:
    dsn = settings.database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    return procrastinate.App(connector=procrastinate.PsycopgConnector(conninfo=dsn))


async def initialize_queue(engine: AsyncEngine, queue: procrastinate.App) -> None:
    async with engine.connect() as connection:
        exists = await connection.scalar(text("SELECT to_regclass('public.procrastinate_jobs')"))
    if exists is None:
        await queue.schema_manager.apply_schema_async()


async def enqueue(queue: procrastinate.App, connection: SQLConnection, job_id: UUID) -> None:
    raw = await connection.get_raw_connection()
    driver = cast(AsyncConnection[object], raw.driver_connection)
    await queue.configure_task("transcribe", connection=driver).defer_async(job_id=str(job_id))
