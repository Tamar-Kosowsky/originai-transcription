import shutil
import subprocess
from pathlib import Path

import pytest

from app.core.errors import ServiceError
from app.services.media import prepare_audio, validate_signature
from tests.conftest import wav_bytes

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg is required")


@pytest.mark.parametrize(("duration", "expected"), [(1, None), (1.025, "duration_exceeded")])
def test_decoded_duration_boundary(tmp_path: Path, duration: float, expected: str | None) -> None:
    source = tmp_path / "original.media"
    source.write_bytes(wav_bytes(duration))
    validate_signature(source.read_bytes())
    output = tmp_path / "audio.wav"
    if expected:
        with pytest.raises(ServiceError) as caught:
            prepare_audio(source, output, max_duration=1, timeout=15)
        assert caught.value.code == expected
    else:
        assert prepare_audio(source, output, max_duration=1, timeout=15) == 1.0


def test_rejects_corrupt_media(tmp_path: Path) -> None:
    source = tmp_path / "original.media"
    source.write_bytes(b"RIFF\x00\x00\x00\x00WAVE")
    validate_signature(source.read_bytes())
    with pytest.raises(ServiceError) as caught:
        prepare_audio(source, tmp_path / "audio.wav", max_duration=1, timeout=15)
    assert caught.value.code == "corrupt_media"


def test_rejects_video_without_audio(tmp_path: Path) -> None:
    source = tmp_path / "original.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=s=32x32:d=0.2",
            "-c:v",
            "mpeg4",
            "-an",
            str(source),
        ],
        check=True,
        timeout=15,
    )
    validate_signature(source.read_bytes())
    with pytest.raises(ServiceError) as caught:
        prepare_audio(source, tmp_path / "audio.wav", max_duration=1, timeout=15)
    assert caught.value.code == "no_audio_stream"


def test_timeout_maps_to_user_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def timeout(*args: object, **kwargs: object) -> None:
        raise subprocess.TimeoutExpired("ffprobe", 0.1)

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(ServiceError) as caught:
        prepare_audio(tmp_path / "original.media", tmp_path / "out.wav", 1, 0.1)
    assert caught.value.code == "media_timeout"
