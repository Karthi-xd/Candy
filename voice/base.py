"""Interfaces every engine follows, so engines can be swapped without touching the session."""
from typing import Protocol

import numpy as np


class SpeechToText(Protocol):
    def transcribe(self, audio: np.ndarray) -> str:
        """audio: mono float32 at 16 kHz."""


class TextToSpeech(Protocol):
    def speak(self, text: str) -> None:
        """Block until the text has been spoken."""


class Listener(Protocol):
    def listen(self, timeout: float | None = None) -> np.ndarray | None:
        """Return one utterance, or None if nobody spoke before the timeout."""


class SpeakerGate(Protocol):
    def check(self, audio: np.ndarray) -> tuple[bool, str]:
        """(is it the enrolled user, reason)."""