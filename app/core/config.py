import hashlib
import json
from pathlib import Path
from typing import Annotated

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_MODEL = "Systran/faster-whisper-base"
BASE_REVISION = "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://transcription:local-demo@db:5432/transcription"
    media_directory: Path = Path("/data/media")
    max_upload_bytes: Annotated[int, Field(gt=0)] = 25 * 1024 * 1024
    max_duration_seconds: Annotated[float, Field(gt=0)] = 180
    upload_timeout_seconds: Annotated[float, Field(gt=0)] = 30
    media_timeout_seconds: Annotated[float, Field(gt=0)] = 15
    max_active_jobs: Annotated[int, Field(ge=1)] = 3
    result_ttl_seconds: Annotated[int, Field(ge=60)] = 86_400
    whisper_model_id: str = BASE_MODEL
    whisper_model_revision: str | None = None
    whisper_device: str = "cpu"
    whisper_compute_type: str = "int8"
    whisper_cpu_threads: Annotated[int, Field(ge=1)] = 4
    whisper_language: str | None = None
    initial_prompt: Annotated[str | None, Field(max_length=1024)] = None

    @property
    def model_revision(self) -> str | None:
        if self.whisper_model_revision:
            return self.whisper_model_revision
        if self.whisper_model_id == BASE_MODEL:
            return BASE_REVISION
        return None

    @property
    def transcription_profile(self) -> str:
        options = (
            "v1",
            self.whisper_model_id,
            self.model_revision,
            self.whisper_device,
            self.whisper_compute_type,
            self.whisper_language or None,
            self.max_duration_seconds,
        )
        return hashlib.sha256(json.dumps(options).encode()).hexdigest()
