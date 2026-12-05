"""Voice lock: is this utterance the enrolled user? A filter, not a security boundary."""
import numpy as np
import sherpa_onnx

from . import config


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


def save_voiceprint(embeddings: list, path=config.VOICEPRINT):
    path.parent.mkdir(parents=True, exist_ok=True)
    np.savez(path, voiceprint=_unit(np.mean(embeddings, axis=0)))


class SpeakerVerifier:
    def __init__(self, embedder=None, path=config.VOICEPRINT, threshold=config.SPEAKER_THRESHOLD):
        if not path.exists():  # fail closed: no voiceprint means no voice commands
            raise RuntimeError("No voiceprint yet. Run: python -m voice.enroll")
        with np.load(path) as data:
            self._voiceprint = data["voiceprint"]
        self._embedder = embedder or Embedder()
        self.threshold = threshold

    def score(self, audio: np.ndarray) -> float:
        return float(np.dot(self._voiceprint, self._embedder.embed(audio)))

    def check(self, audio: np.ndarray) -> tuple[bool, str]:
        if len(audio) < config.MIN_SPEECH_SECONDS * config.SAMPLE_RATE:
            return False, "too short to verify, say a full sentence"
        score = self.score(audio)
        return score >= self.threshold, f"voice match {score:.2f}, needs {self.threshold:.2f}"