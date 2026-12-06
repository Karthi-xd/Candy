"""Microphone capture with voice activity detection."""
import logging
import time
from collections.abc import Iterator

import numpy as np
import sherpa_onnx
import sounddevice as sd

from . import config

logger = logging.getLogger(__name__)

BLOCK = 512  # samples; the window size the Silero VAD expects


def rms(samples: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(samples)))) if len(samples) else 0.0


def apply_devices(settings) -> None:
    """Use the microphone/speaker you picked with `python -m voice.devices`."""
    current = sd.default.device
    try:
        sd.default.device = (
            current[0] if settings.input_device is None else settings.input_device,
            current[1] if settings.output_device is None else settings.output_device,
        )
    except (ValueError, sd.PortAudioError):
        logger.warning("Saved audio device not found; using the system default")


class Microphone:
    def __init__(self):
        vad = sherpa_onnx.VadModelConfig()
        vad.silero_vad.model = str(config.VAD_MODEL)
        vad.silero_vad.threshold = config.VAD_THRESHOLD
        vad.silero_vad.min_silence_duration = config.END_SILENCE_SECONDS
        vad.silero_vad.min_speech_duration = 0.25
        vad.silero_vad.max_speech_duration = 20
        vad.sample_rate = config.SAMPLE_RATE
        self._vad = sherpa_onnx.VoiceActivityDetector(vad, buffer_size_in_seconds=60)

    def listen(self, timeout: float | None = None) -> np.ndarray | None:
        # The stream is opened per utterance, so Candy never records her own replies.
        with sd.InputStream(samplerate=config.SAMPLE_RATE, channels=1, dtype="float32") as stream:
            return self.segment(lambda: stream.read(BLOCK)[0][:, 0], timeout)

    def segments(self) -> Iterator[np.ndarray]:
        """Utterance after utterance on ONE open stream (used for enrollment, where Candy is silent)."""
        with sd.InputStream(samplerate=config.SAMPLE_RATE, channels=1, dtype="float32") as stream:
            self._vad.reset()
            while True:
                self._vad.accept_waveform(stream.read(BLOCK)[0][:, 0])
                while not self._vad.empty():
                    samples = np.array(self._vad.front.samples, dtype=np.float32)
                    self._vad.pop()
                    if rms(samples) >= config.MIN_RMS:
                        yield samples

    def segment(self, read_block, timeout=None) -> np.ndarray | None:
        self._vad.reset()
        started = time.monotonic()
        heard = False
        while True:
            self._vad.accept_waveform(read_block())
            heard = heard or self._vad.is_speech_detected()
            while not self._vad.empty():
                samples = np.array(self._vad.front.samples, dtype=np.float32)
                self._vad.pop()
                if rms(samples) >= config.MIN_RMS:  # a click or hum, not a person: keep waiting
                    return samples
                logger.debug("ignored a near-silent sound")
                heard = False  # so the timeout still applies; otherwise a faint click would wait forever
            if timeout and not heard and time.monotonic() - started > timeout:
                return None