import io
import wave


def wav_bytes(seconds: float = 0.1) -> bytes:
    wav = io.BytesIO()
    with wave.open(wav, "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        audio.writeframes(b"\0\0" * int(seconds * 16_000))
    return wav.getvalue()
