import asyncio

from fastapi import APIRouter, Request
from sqlalchemy.exc import SQLAlchemyError

from app.core.errors import ServiceError
from app.db.session import ping

router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live")
async def live() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/ready")
async def ready(request: Request) -> dict[str, str]:
    try:
        async with asyncio.timeout(2):
            await ping(request.app.state.engine)
    except (SQLAlchemyError, TimeoutError) as error:
        raise ServiceError("database_unavailable", "The database is not ready.", 503) from error
    return {"status": "ready"}
