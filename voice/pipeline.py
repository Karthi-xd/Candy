"""Offline engines: faster-whisper (speech to text) and Piper (text to speech)."""
import re

import numpy as np
import sounddevice as sd

from . import config


class WhisperSTT:
    def __init__(self):
        from faster_whisper import WhisperModel

        self._model = WhisperModel(
            config.WHISPER_MODEL, device="cpu", compute_type="int8",
            download_root=str(config.MODELS / "whisper"),
        )

    def transcribe(self, audio: np.ndarray) -> str:
        segments, _ = self._model.transcribe(
            audio, language="en", beam_size=1,
            initial_prompt="Candy, open Spotify, YouTube, Chrome, VS Code.",
        )
        return " ".join(s.text.strip() for s in segments).strip()


def clean_for_speech(text: str) -> str:
    text = re.sub(r"```.*?```", " code shown on screen. ", text, flags=re.S)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"https?://\S+", "a link", text)
    return re.sub(r"\s+", " ", re.sub(r"[*_`#>|]", "", text)).strip()


class PiperTTS:
    def __init__(self):
        try:
            from piper_tts import PiperVoice
        except ImportError:  # older releases
            from piper import PiperVoice
        path = config.MODELS / f"{config.PIPER_VOICE}.onnx"
        if not path.exists():
            raise RuntimeError("Piper voice missing. Run: python -m voice.setup_models")
        self._voice = PiperVoice.load(path)

    def speak(self, text: str) -> None:
        text = clean_for_speech(text)
        if not text:
            return
        for chunk in self._voice.synthesize(text):  # one chunk per sentence
            sd.play(chunk.audio_int16_array, chunk.sample_rate)
            sd.wait()