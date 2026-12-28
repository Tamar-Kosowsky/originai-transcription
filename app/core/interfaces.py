from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True)
class StoredMedia:
    digest: str
    header: bytes


@dataclass(frozen=True)
class Segment:
    start: float
    end: float
    text: str


@dataclass(frozen=True)
class Transcript:
    text: str
    language: str
    language_probability: float | None
    duration_seconds: float
    segments: list[Segment]


class StorageBackend(Protocol):
    async def write(
        self, job_id: UUID, chunks: AsyncIterator[bytes], limit: int
    ) -> StoredMedia: ...

    def path(self, job_id: UUID) -> Path: ...

    def remove(self, job_id: UUID) -> None: ...


class Transcriber(Protocol):
    def transcribe(self, wav: Path, duration: float, prompt: str | None) -> Transcript: ...
