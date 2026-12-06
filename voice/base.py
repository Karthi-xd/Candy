"""Interfaces every engine follows, so engines can be swapped without touching the session."""
from dataclasses import dataclass
from typing import Protocol

import numpy as np


class SpeechToText(Protocol):
    def transcribe(self, audio: np.ndarray) -> str:
        """audio: mono float32 at 16 kHz. Returns "" when there was no real speech."""


class TextToSpeech(Protocol):
    def say(self, text: str) -> None:
        """Queue text to be spoken and return immediately."""

    def speak(self, text: str) -> None:
        """Speak text and block until it has been spoken."""

    def wait(self, timeout: float | None = None) -> bool:
        """Block until everything queued has been spoken. False if the timeout ran out."""

    def stop(self) -> None:
        """Cut off whatever is being spoken and drop the queue."""


class Listener(Protocol):
    def listen(self, timeout: float | None = None) -> np.ndarray | None:
        """Return one utterance, or None if nobody spoke before the timeout."""


@dataclass
class Verdict:
    """The voice lock's decision. Never shown to the user unless --debug."""

    status: str  # "accepted" | "borderline" | "rejected" | "too_short"
    score: float = 0.0
    embedding: np.ndarray | None = None
    reason: str = ""

    @property
    def allowed(self) -> bool:
        return self.status == "accepted"


class SpeakerGate(Protocol):
    def check(self, audio: np.ndarray, *, in_conversation: bool = False) -> Verdict:
        """Is this the enrolled user?"""

    def learn(self, verdict: Verdict, seconds: float) -> None:
        """Quietly refine the voiceprint after a confirmed utterance."""