import wave
from pathlib import Path

import numpy as np
from faster_whisper import WhisperModel

from app.core.config import Settings
from app.core.errors import ServiceError
from app.core.interfaces import Segment, Transcript


class WhisperTranscriber:
    def __init__(self, settings: Settings) -> None:
        self.language = settings.whisper_language or None
        # One warm CPU model per worker. Production gives each GPU worker its own replica.
        self.model = WhisperModel(
            settings.whisper_model_id,
            device=settings.whisper_device,
            compute_type=settings.whisper_compute_type,
            cpu_threads=settings.whisper_cpu_threads,
            revision=settings.model_revision,
        )

    def transcribe(self, wav: Path, duration: float, prompt: str | None) -> Transcript:
        with wave.open(str(wav), "rb") as audio:
            pcm = audio.readframes(audio.getnframes())
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / np.float32(32768)
        generated, info = self.model.transcribe(
            samples,
            task="transcribe",
            language=self.language,
            vad_filter=True,
            initial_prompt=prompt,
            beam_size=3,
        )
        segments = [
            Segment(start=max(0.0, item.start), end=min(duration, item.end), text=item.text.strip())
            for item in generated
            if item.text.strip() and 0 <= item.start <= min(duration, item.end)
        ]
        if not segments:
            raise ServiceError("empty_speech", "No speech was detected.")
        return Transcript(
            text=" ".join(segment.text for segment in segments),
            language=info.language,
            language_probability=None if self.language else info.language_probability,
            duration_seconds=duration,
            segments=segments,
        )
