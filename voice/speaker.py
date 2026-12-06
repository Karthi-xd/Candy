"""Voice lock: is this utterance the enrolled user? A filter, not a security boundary.

How it decides (nothing here is shown to the user unless you run with --debug):
  * Your voiceprint is a *bank* of many embeddings, not a single average, so it copes with
    you sounding different near/far from the mic, tired, or speaking quickly.
  * A score at or above the threshold is accepted.
  * A slightly lower score is "borderline": accepted only if you address Candy by name,
    or if you are already mid-conversation. Much lower scores are ignored and never transcribed.
  * Confident matches quietly refine the voiceprint over time (it can only ever drift toward
    voices that also match your original enrollment).
"""
import logging
import os
from dataclasses import dataclass, field

import numpy as np
import sherpa_onnx

from . import config
from .base import Verdict

logger = logging.getLogger(__name__)

BORDERLINE_MARGIN = 0.15   # below the threshold, down to here, you can still be recognised
LEARN_MARGIN = 0.12        # only utterances this far above the threshold teach the voiceprint
MAX_ADAPTIVE = 40
MAX_ENROLL = 240
SHORT_SECONDS = 0.5        # shorter than this cannot be verified at all


def _unit(vector: np.ndarray) -> np.ndarray:
    return vector / (np.linalg.norm(vector) + 1e-9)


class Embedder:
    def __init__(self):
        settings = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(config.SPEAKER_MODEL), num_threads=2
        )
        self._extractor = sherpa_onnx.SpeakerEmbeddingExtractor(settings)

    def embed(self, audio: np.ndarray) -> np.ndarray:
        stream = self._extractor.create_stream()
        stream.accept_waveform(sample_rate=config.SAMPLE_RATE, waveform=audio)
        stream.input_finished()
        return _unit(np.array(self._extractor.compute(stream), dtype=np.float32))

    def embed_windows(self, audio: np.ndarray, window: float = 3.0, hop: float = 1.5) -> list[np.ndarray]:
        """Several embeddings from one recording: overlapping windows (or the whole clip if short)."""
        size, step = int(window * config.SAMPLE_RATE), int(hop * config.SAMPLE_RATE)
        if len(audio) < 1.5 * config.SAMPLE_RATE:
            return []
        if len(audio) <= size:
            return [self.embed(audio)]
        starts = range(0, len(audio) - size + 1, step)
        return [self.embed(audio[s:s + size]) for s in starts]


@dataclass
class VoicePrint:
    enroll: np.ndarray                      # (N, D) from your enrollment; never discarded
    adaptive: np.ndarray = field(default_factory=lambda: np.zeros((0, 0), np.float32))
    threshold: float | None = None

    @property
    def bank(self) -> np.ndarray:
        return np.vstack([self.enroll, self.adaptive]) if len(self.adaptive) else self.enroll

    @classmethod
    def load(cls, path=None) -> "VoicePrint":
        path = path or config.VOICEPRINT
        if not path.exists():  # fail closed: no voiceprint means no voice commands
            raise RuntimeError("No voiceprint yet. Run: python -m voice.enroll")
        with np.load(path) as data:
            if "enroll" in data:
                threshold = float(data["threshold"]) if "threshold" in data and not np.isnan(data["threshold"]) else None
                return cls(data["enroll"], data["adaptive"], threshold)
            return cls(np.asarray(data["voiceprint"], dtype=np.float32)[None, :])  # the original single-vector file

    def save(self, path=None) -> None:
        path = path or config.VOICEPRINT
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_suffix(".tmp")
        adaptive = self.adaptive if len(self.adaptive) else np.zeros((0, self.enroll.shape[1]), np.float32)
        threshold = np.nan if self.threshold is None else self.threshold
        with open(part, "wb") as handle:
            np.savez(handle, enroll=self.enroll, adaptive=adaptive, threshold=threshold, version=2)
        os.replace(part, path)


def save_voiceprint(embeddings: list, path=None, merge: bool = False) -> VoicePrint:
    path = path or config.VOICEPRINT
    fresh = np.vstack(embeddings).astype(np.float32)
    if merge and path.exists():
        old = VoicePrint.load(path)
        fresh = np.vstack([old.enroll, fresh])[-MAX_ENROLL:]
        printed = VoicePrint(fresh, old.adaptive, old.threshold)
    else:
        printed = VoicePrint(fresh)
    printed.save(path)
    return printed


def consistency(embeddings: list[np.ndarray]) -> tuple[float, np.ndarray]:
    """How alike a set of embeddings are (mean similarity to their centre), and each one's similarity."""
    matrix = np.vstack(embeddings)
    centre = _unit(matrix.mean(axis=0))
    sims = matrix @ centre
    return float(sims.mean()), sims


def dominant_cluster(embeddings: list[np.ndarray], link: float = 0.4) -> np.ndarray:
    """Boolean mask of the largest group of mutually similar embeddings (the main speaker).
    Unlike "similarity to the average", this notices a recording that is half one person, half another."""
    matrix = np.vstack(embeddings)
    close = (matrix @ matrix.T) >= link
    return close[int(np.argmax(close.sum(axis=1)))]


class SpeakerVerifier:
    def __init__(self, embedder=None, path=None, threshold=None):
        self.path = path or config.VOICEPRINT
        self.voiceprint = VoicePrint.load(self.path)
        self.embedder = embedder or Embedder()
        self.threshold = next(
            t for t in (threshold, config.SPEAKER_THRESHOLD, self.voiceprint.threshold,
                        config.DEFAULT_SPEAKER_THRESHOLD) if t is not None
        )
        self._unsaved = 0

    # -- scoring ----------------------------------------------------------- #

    @staticmethod
    def _score(embedding: np.ndarray, bank: np.ndarray) -> float:
        sims = bank @ embedding
        top = np.sort(sims)[-min(3, len(sims)):].mean()  # best matches: handles "different mic position" modes
        centre = _unit(bank.mean(axis=0)) @ embedding    # overall match: resists one lucky sample
        return float(0.5 * top + 0.5 * centre)

    def score(self, audio: np.ndarray) -> float:
        return self._score(self.embedder.embed(audio), self.voiceprint.bank)

    @property
    def floor(self) -> float:
        return self.threshold - BORDERLINE_MARGIN

    # -- the decision ------------------------------------------------------ #

    def check(self, audio: np.ndarray, *, in_conversation: bool = False) -> Verdict:
        seconds = len(audio) / config.SAMPLE_RATE
        if seconds < SHORT_SECONDS or (seconds < config.MIN_SPEECH_SECONDS and not in_conversation):
            return Verdict("too_short", reason=f"{seconds:.1f}s is too short to verify")

        embedding = self.embedder.embed(audio)
        score = self._score(embedding, self.voiceprint.bank)
        detail = f"score {score:.2f} (accept {self.threshold:.2f}, floor {self.floor:.2f})"

        if seconds < config.MIN_SPEECH_SECONDS:  # short follow-up like "yes" or "stop": noisier, so stricter
            status = "accepted" if score >= self.floor + 0.05 else "rejected"
        elif score >= self.threshold:
            status = "accepted"
        elif score >= self.floor:
            status = "accepted" if in_conversation else "borderline"
        else:
            status = "rejected"
        return Verdict(status, score, embedding, detail)

    # -- quiet learning ---------------------------------------------------- #

    def learn(self, verdict: Verdict, seconds: float) -> None:
        """Refine the voiceprint after an accepted utterance. Gated on the ORIGINAL enrollment,
        so the voiceprint can never drift toward a voice that doesn't also match it."""
        if verdict.embedding is None or verdict.status != "accepted" or seconds < 1.5:
            return
        if self._score(verdict.embedding, self.voiceprint.enroll) < self.threshold + LEARN_MARGIN:
            return
        adaptive = self.voiceprint.adaptive
        row = verdict.embedding[None, :]
        adaptive = row if not len(adaptive) else np.vstack([adaptive, row])
        self.voiceprint.adaptive = adaptive[-MAX_ADAPTIVE:]
        self._unsaved += 1
        if self._unsaved >= 10:
            self.save()

    def save(self) -> None:
        if not self._unsaved:
            return
        try:
            self.voiceprint.save(self.path)
            self._unsaved = 0
        except OSError:
            logger.exception("Could not save the updated voiceprint")

    def reload(self) -> None:
        self.voiceprint = VoicePrint.load(self.path)
        self._unsaved = 0