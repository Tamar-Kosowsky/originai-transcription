import json
import subprocess
import wave
from pathlib import Path
from time import monotonic

from app.core.errors import ServiceError

DEMUXERS = "wav,mp3,mov,mp4,m4a,3gp,3g2,mj2,ogg,matroska,webm"
INPUT_LIMITS = (
    "-max_alloc",
    "67108864",
    "-protocol_whitelist",
    "file",
    "-format_whitelist",
    DEMUXERS,
    "-probesize",
    "5000000",
    "-analyzeduration",
    "5000000",
)
SAMPLE_RATE = 16_000


def validate_signature(header: bytes) -> None:
    wave_file = header.startswith((b"RIFF", b"RF64")) and header[8:12] == b"WAVE"
    mpeg_audio = len(header) >= 2 and header[0] == 255 and header[1] & 224 == 224
    mp4_family = header[4:8] in (b"ftyp", b"moov", b"mdat", b"wide")
    webm = header.startswith(b"\x1a\x45\xdf\xa3") and b"\x42\x82\x84webm" in header
    if not (wave_file or mpeg_audio or mp4_family or webm or header.startswith((b"ID3", b"OggS"))):
        raise ServiceError("unsupported_media_type", "Choose a supported audio or video file.", 415)


def run_media_command(args: list[str], deadline: float, *, capture: bool = False) -> bytes:
    try:
        result = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=max(0.001, deadline - monotonic()),
            check=True,
        )
    except subprocess.TimeoutExpired as error:
        raise ServiceError("media_timeout", "The media took too long to decode.") from error
    except subprocess.CalledProcessError as error:
        raise ServiceError("corrupt_media", "The media file could not be decoded.") from error
    return result.stdout if capture else b""


def prepare_audio(source: Path, wav: Path, max_duration: float, timeout: float) -> float:
    # These flags bound local decoding. Public uploads also need OS-level decoder isolation.
    deadline = monotonic() + timeout
    probe = run_media_command(
        [
            "ffprobe",
            "-v",
            "error",
            *INPUT_LIMITS,
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=index",
            "-of",
            "json",
            str(source),
        ],
        deadline,
        capture=True,
    )
    if not json.loads(probe).get("streams"):
        raise ServiceError("no_audio_stream", "This file has no audio track.")
    run_media_command(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            "-threads",
            "1",
            *INPUT_LIMITS,
            "-i",
            str(source),
            "-map",
            "0:a:0",
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(SAMPLE_RATE),
            "-c:a",
            "pcm_s16le",
            "-t",
            str(max_duration + 1),
            "-f",
            "wav",
            str(wav),
        ],
        deadline,
    )
    with wave.open(str(wav), "rb") as audio:
        duration = audio.getnframes() / SAMPLE_RATE
    if duration > max_duration:
        raise ServiceError(
            "duration_exceeded", f"The audio is longer than {max_duration:g} seconds."
        )
    if duration == 0:
        raise ServiceError("empty_speech", "No speech was detected.")
    return duration
