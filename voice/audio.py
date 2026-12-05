"""Microphone capture with voice activity detection."""
import time

import numpy as np
import sherpa_onnx
import sounddevice as sd

from . import config

BLOCK = 512  # samples; the window size the Silero VAD expects


class Microphone:
    def __init__(self):
        vad = sherpa_onnx.VadModelConfig()
        vad.silero_vad.model = str(config.VAD_MODEL)
        vad.silero_vad.min_silence_duration = config.END_SILENCE_SECONDS
        vad.silero_vad.min_speech_duration = 0.25
        vad.silero_vad.max_speech_duration = 20
        vad.sample_rate = config.SAMPLE_RATE
        self._vad = sherpa_onnx.VoiceActivityDetector(vad, buffer_size_in_seconds=60)

    def listen(self, timeout: float | None = None) -> np.ndarray | None:
        # The stream is opened per utterance, so Candy never records her own replies.
        with sd.InputStream(samplerate=config.SAMPLE_RATE, channels=1, dtype="float32") as stream:
            return self.segment(lambda: stream.read(BLOCK)[0][:, 0], timeout)

    def segment(self, read_block, timeout=None) -> np.ndarray | None:
        self._vad.reset()
        started = time.monotonic()
        heard = False
        while True:
            self._vad.accept_waveform(read_block())
            heard = heard or self._vad.is_speech_detected()
            if not self._vad.empty():
                samples = np.array(self._vad.front.samples, dtype=np.float32)
                self._vad.pop()
                return samples
            if timeout and not heard and time.monotonic() - started > timeout:
                return None