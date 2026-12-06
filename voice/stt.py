"""Speech to text with faster-whisper, tuned to ignore the junk Whisper invents from noise."""
import logging
import re

import numpy as np

from . import config

logger = logging.getLogger(__name__)

# What Whisper "hears" in silence or noise. Only dropped when the model itself was unsure.
_PHANTOMS = {
    "you", "thank you", "thanks", "thanks for watching", "thank you for watching",
    "bye", "bye bye", "subscribe", "please subscribe",
}
_PROMPT = "Candy, open Spotify, YouTube, Chrome, VS Code, WhatsApp. Check the battery and volume."


def _norm(text: str) -> str:
    return re.sub(r"[^a-z' ]", "", text.lower()).strip()


class WhisperSTT:
    def __init__(self):
        from faster_whisper import WhisperModel

        self._model = WhisperModel(
            config.WHISPER_MODEL, device="cpu", compute_type="int8",
            download_root=str(config.MODELS / "whisper"),
        )
        self.transcribe(np.zeros(config.SAMPLE_RATE, dtype=np.float32))  # warm up: first real call is then fast

    def transcribe(self, audio: np.ndarray) -> str:
        segments, _ = self._model.transcribe(
            audio, language="en", beam_size=config.WHISPER_BEAM,
            initial_prompt=_PROMPT,
            condition_on_previous_text=False,  # each utterance stands alone; stops repetition loops
            no_speech_threshold=0.6, log_prob_threshold=-1.0,
            without_timestamps=True,
        )
        kept = []
        for segment in segments:
            unsure = segment.avg_logprob < -0.7
            if segment.no_speech_prob > 0.6 and unsure:
                logger.debug("dropped non-speech segment: %r", segment.text)
                continue
            if unsure and _norm(segment.text) in _PHANTOMS:
                logger.debug("dropped phantom phrase: %r", segment.text)
                continue
            kept.append(segment.text.strip())
        return " ".join(kept).strip()