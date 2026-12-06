"""Speech engines. Each turns text into audio; nothing here plays sound or touches threads."""
import json
import logging
from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np

from . import config
from .text import Pronouncer

logger = logging.getLogger(__name__)


class VoiceNotInstalled(RuntimeError):
    pass


@dataclass(frozen=True)
class Voice:
    engine: str            # "piper" | "kokoro"
    name: str              # Piper model name, or Kokoro speaker name
    speaker: int | None = None

    @property
    def key(self) -> str:
        return f"{self.engine}:{self.name}" + ("" if self.speaker is None else f"#{self.speaker}")


# --------------------------------------------------------------------------- #
# Piper: fast and light, many languages, many voices
# --------------------------------------------------------------------------- #

class PiperEngine:
    name = "piper"

    def __init__(self):
        self._voice = None
        self._loaded: Voice | None = None
        self._base_length = 1.0

    @staticmethod
    def model_path(name: str):
        return config.MODELS / f"{name}.onnx"

    def available(self, voice: Voice) -> bool:
        return self.model_path(voice.name).exists()

    def load(self, voice: Voice) -> None:
        if self._loaded == voice:
            return
        path = self.model_path(voice.name)
        if not path.exists():
            raise VoiceNotInstalled(f"Piper voice '{voice.name}' is not downloaded. Run: python -m voice.voices")
        try:
            from piper_tts import PiperVoice
        except ImportError:  # older releases
            from piper import PiperVoice
        self._voice = PiperVoice.load(path)
        self._base_length = float(getattr(getattr(self._voice, "config", None), "length_scale", 1.0) or 1.0)
        self._loaded = voice

    def synthesize(self, text: str, speed: float) -> Iterator[tuple[np.ndarray, int]]:
        try:
            from piper_tts import SynthesisConfig
        except ImportError:
            from piper import SynthesisConfig
        settings = SynthesisConfig(speaker_id=self._loaded.speaker, length_scale=self._base_length / speed)
        for chunk in self._voice.synthesize(text, syn_config=settings):
            yield chunk.audio_int16_array, chunk.sample_rate


# --------------------------------------------------------------------------- #
# Kokoro (via sherpa-onnx): much more natural, 28 English voices, needs a stronger CPU
# --------------------------------------------------------------------------- #

# (id, name, label, accent, gender). IDs come from the model's own metadata and are fixed.
KOKORO_VOICES = [
    (3, "af_heart", "Heart", "American", "female"), (2, "af_bella", "Bella", "American", "female"),
    (6, "af_nicole", "Nicole", "American", "female"), (9, "af_sarah", "Sarah", "American", "female"),
    (10, "af_sky", "Sky", "American", "female"), (0, "af_alloy", "Alloy", "American", "female"),
    (1, "af_aoede", "Aoede", "American", "female"), (4, "af_jessica", "Jessica", "American", "female"),
    (5, "af_kore", "Kore", "American", "female"), (7, "af_nova", "Nova", "American", "female"),
    (8, "af_river", "River", "American", "female"),
    (11, "am_adam", "Adam", "American", "male"), (16, "am_michael", "Michael", "American", "male"),
    (12, "am_echo", "Echo", "American", "male"), (13, "am_eric", "Eric", "American", "male"),
    (14, "am_fenrir", "Fenrir", "American", "male"), (15, "am_liam", "Liam", "American", "male"),
    (17, "am_onyx", "Onyx", "American", "male"), (18, "am_puck", "Puck", "American", "male"),
    (19, "am_santa", "Santa", "American", "male"),
    (21, "bf_emma", "Emma", "British", "female"), (22, "bf_isabella", "Isabella", "British", "female"),
    (20, "bf_alice", "Alice", "British", "female"), (23, "bf_lily", "Lily", "British", "female"),
    (26, "bm_george", "George", "British", "male"), (27, "bm_lewis", "Lewis", "British", "male"),
    (24, "bm_daniel", "Daniel", "British", "male"), (25, "bm_fable", "Fable", "British", "male"),
]
KOKORO_IDS = {name: sid for sid, name, *_ in KOKORO_VOICES}
KOKORO_FILES = ("model.int8.onnx", "voices.bin", "tokens.txt", "lexicon-us-en.txt")
KOKORO_URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/"
              "kokoro-int8-multi-lang-v1_0.tar.bz2")


def kokoro_installed() -> bool:
    return all((config.KOKORO_DIR / f).exists() for f in KOKORO_FILES)


class KokoroEngine:
    name = "kokoro"

    def __init__(self):
        self._tts = None
        self._pronouncer: Pronouncer | None = None
        self._sid = 3

    def available(self, voice: Voice) -> bool:
        return kokoro_installed() and voice.name in KOKORO_IDS

    def load(self, voice: Voice) -> None:
        if voice.name not in KOKORO_IDS:
            raise VoiceNotInstalled(f"Unknown Kokoro voice '{voice.name}'")
        if not kokoro_installed():
            raise VoiceNotInstalled("The Kokoro voices are not downloaded. Run: python -m voice.voices")
        self._sid = KOKORO_IDS[voice.name]
        if self._tts is not None:
            return  # one model serves every Kokoro voice; switching is just a different speaker id
        import os

        import sherpa_onnx

        folder = config.KOKORO_DIR
        kokoro = sherpa_onnx.OfflineTtsKokoroModelConfig(
            model=str(folder / "model.int8.onnx"), voices=str(folder / "voices.bin"),
            tokens=str(folder / "tokens.txt"), lexicon=str(folder / "lexicon-us-en.txt"),
            data_dir=str(folder / "espeak-ng-data") if (folder / "espeak-ng-data").exists() else "",
        )
        self._tts = sherpa_onnx.OfflineTts(sherpa_onnx.OfflineTtsConfig(
            model=sherpa_onnx.OfflineTtsModelConfig(
                kokoro=kokoro, num_threads=max(1, min(4, (os.cpu_count() or 2) - 1)), provider="cpu"),
            max_num_sentences=1,
        ))
        extra = {}
        try:  # your own fixes: {"Zomato": "zo mah toe"} in voice/data/pronunciations.json
            extra = json.loads((config.DATA / "pronunciations.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        self._pronouncer = Pronouncer(folder / "lexicon-us-en.txt", extra)

    def synthesize(self, text: str, speed: float) -> Iterator[tuple[np.ndarray, int]]:
        spoken = self._pronouncer.prepare(text)
        audio = self._tts.generate(spoken, sid=self._sid, speed=speed)
        samples = np.asarray(audio.samples, dtype=np.float32)
        if len(samples):
            yield (np.clip(samples, -1, 1) * 32767).astype(np.int16), audio.sample_rate