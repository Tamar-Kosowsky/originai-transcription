from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.main import create_app
from app.services.jobs import JobService
from app.services.storage import LocalStorage
from tests.conftest import wav_bytes


class UnusedStore:
    async def admit(self, *args: object) -> None:
        raise AssertionError("Invalid input should be rejected before queueing")


async def test_unsupported_content_is_rejected_and_removed(tmp_path: Path) -> None:
    settings = Settings(media_directory=tmp_path)
    app = create_app(settings)
    app.state.jobs = JobService(UnusedStore(), LocalStorage(tmp_path), settings)  # type: ignore[arg-type]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/v1/jobs", files={"file": ("fake.wav", b"<html>no</html>")}
        )
    assert response.status_code == 415
    assert response.json()["code"] == "unsupported_media_type"
    assert list(tmp_path.iterdir()) == []


async def test_size_limit_is_applied_without_content_length(tmp_path: Path) -> None:
    settings = Settings(media_directory=tmp_path, max_upload_bytes=2048)
    app = create_app(settings)
    app.state.jobs = JobService(UnusedStore(), LocalStorage(tmp_path), settings)  # type: ignore[arg-type]
    chunks_sent = 0

    async def multipart() -> AsyncIterator[bytes]:
        nonlocal chunks_sent
        yield b'--file\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\n\r\n'
        yield wav_bytes()
        for _ in range(12):
            chunks_sent += 1
            yield b"\x00" * 8192
        yield b"\r\n--file--\r\n"

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/v1/jobs",
            content=multipart(),
            headers={"Content-Type": "multipart/form-data; boundary=file"},
        )
    assert response.status_code == 413
    assert response.json()["code"] == "upload_too_large"
    assert chunks_sent < 12
    assert list(tmp_path.iterdir()) == []


async def test_copy_limits_file_size_below_multipart_envelope(tmp_path: Path) -> None:
    settings = Settings(media_directory=tmp_path, max_upload_bytes=1024)
    app = create_app(settings)
    app.state.jobs = JobService(UnusedStore(), LocalStorage(tmp_path), settings)  # type: ignore[arg-type]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/v1/jobs", files={"file": ("a.wav", wav_bytes())})
    assert response.status_code == 413
    assert list(tmp_path.iterdir()) == []


async def test_storage_removes_partial_upload(tmp_path: Path) -> None:
    storage = LocalStorage(tmp_path)

    async def disconnected() -> AsyncIterator[bytes]:
        yield b"some data"
        raise ConnectionError("client disconnected")

    try:
        await storage.write(uuid4(), disconnected(), limit=256)
    except ConnectionError:
        pass
    else:
        raise AssertionError("Expected upload failure")
    assert list(tmp_path.iterdir()) == []
