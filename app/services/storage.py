import asyncio
import hashlib
import os
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID

from app.core.errors import ServiceError
from app.core.interfaces import StoredMedia


class LocalStorage:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)

    def path(self, job_id: UUID) -> Path:
        return self.directory / f"{job_id}.media"

    def remove(self, job_id: UUID) -> None:
        self.path(job_id).unlink(missing_ok=True)

    async def write(self, job_id: UUID, chunks: AsyncIterator[bytes], limit: int) -> StoredMedia:
        # Compose shares a private volume. Production can stage an immutable object in S3.
        final_path = self.path(job_id)
        partial_path = final_path.with_suffix(".part")
        digest = hashlib.sha256()
        header = b""
        size = 0
        try:
            with partial_path.open("xb") as output:
                async for chunk in chunks:
                    size += len(chunk)
                    if size > limit:
                        raise ServiceError(
                            "upload_too_large", "The file exceeds the upload limit.", 413
                        )
                    header += chunk[: 4096 - len(header)]
                    digest.update(chunk)
                    await asyncio.to_thread(output.write, chunk)
                if not size:
                    raise ServiceError("empty_upload", "Choose a non-empty file.")
                await asyncio.to_thread(output.flush)
                await asyncio.to_thread(os.fsync, output.fileno())
            partial_path.replace(final_path)
            with_directory = os.open(self.directory, os.O_RDONLY)
            try:
                await asyncio.to_thread(os.fsync, with_directory)
            finally:
                os.close(with_directory)
        except BaseException:
            partial_path.unlink(missing_ok=True)
            final_path.unlink(missing_ok=True)
            raise
        return StoredMedia(digest.hexdigest(), header)
