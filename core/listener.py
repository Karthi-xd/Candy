"""Hands-free listener for Candy (no push-to-talk).

How it works
  1. The microphone is always open, but audio is only processed when someone speaks
     (simple loudness gate), so the CPU stays idle in a quiet room.
  2. Each spoken phrase is transcribed locally with faster-whisper.
  3. While ASLEEP it only looks for a wake phrase ("wake up", "hey candy", ...).
     Anything else is ignored and thrown away.
  4. While AWAKE every phrase goes to Candy. After `conversation_timeout` seconds of
     nothing (or "go to sleep") it goes back to sleep.

Needs: pip install sounddevice numpy faster-whisper
The first run downloads the Whisper model once (needs internet); after that it is offline.
"""
import collections
import logging
import os
import re
import threading
import time

log = logging.getLogger(__name__)

SAMPLE_RATE = 16000
BLOCK_SECONDS = 0.03
BLOCK = int(SAMPLE_RATE * BLOCK_SECONDS)

DEFAULT_WAKE_PHRASES = (
    "wake up candy", "wakeup candy", "hey candy", "okay candy", "ok candy",
    "wake up", "wakeup",
)
SLEEP_PHRASES = ("go to sleep", "sleep now", "stop listening", "goodbye candy", "bye candy")


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", text.lower())).strip()


class HandsFreeListener:
    def __init__(
        self,
        on_wake,
        on_utterance,
        on_sleep=None,
        on_level=None,
        on_speech_start=None,        # you started talking (instant feedback in the UI)
        on_speech_end=None,          # you stopped; transcription is starting
        on_speech_abort=None,        # it was only noise / nothing understood: go back to the resting status
        mute_check=None,             # callable -> True while Candy's own voice is playing
        wake_phrases=DEFAULT_WAKE_PHRASES,
        model_size="base.en",        # "tiny.en" is faster; use "base"/"small" + language=None for other languages
        language="en",
        conversation_timeout=12.0,   # seconds of silence before going back to sleep
        end_silence=0.6,             # seconds of silence that end a phrase (lower = faster reply)
        device=None,                 # sounddevice input device index/name (None = default mic)
        start_awake=False,           # True = already listening for commands, no wake phrase needed at first
    ):
        self.on_wake = on_wake
        self.on_utterance = on_utterance
        self.on_sleep = on_sleep
        self.on_level = on_level
        self.on_speech_start = on_speech_start
        self.on_speech_end = on_speech_end
        self.on_speech_abort = on_speech_abort
        self.mute_check = mute_check
        self.wake_phrases = sorted((_normalize(p) for p in wake_phrases), key=len, reverse=True)
        self.model_size = model_size
        self.language = language
        self.conversation_timeout = conversation_timeout
        self.end_blocks = int(end_silence / BLOCK_SECONDS)
        self.device = device

        self.awake = start_awake
        self.muted = False            # set True while Candy is busy so it never hears itself
        self._last_activity = time.time()
        self._stop = threading.Event()
        self._thread = None

    # ---- public ----------------------------------------------------------
    def start(self):
        self._thread = threading.Thread(target=self._run, name="candy-listener", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def touch(self):
        """Reset the sleep timer (call after Candy finishes a reply)."""
        self._last_activity = time.time()

    def sleep(self):
        if self.awake:
            self.awake = False
            if self.on_sleep:
                self.on_sleep()

    # ---- internals -------------------------------------------------------
    def _run(self):
        try:
            import numpy as np
            import sounddevice as sd
            from faster_whisper import WhisperModel
        except ImportError as error:
            log.error("Listener disabled, missing package: %s (pip install sounddevice numpy faster-whisper)", error)
            return

        try:
            model = WhisperModel(self.model_size, device="cpu", compute_type="int8",
                                 cpu_threads=max(2, (os.cpu_count() or 4) - 1))
        except Exception:
            log.exception("Could not load the Whisper model")
            return

        def transcribe(audio):
            segments, _ = model.transcribe(
                audio, language=self.language, vad_filter=True,
                beam_size=1, condition_on_previous_text=False,
            )
            return " ".join(s.text.strip() for s in segments).strip()

        pre_buffer = collections.deque(maxlen=10)    # ~0.3 s kept from before speech starts
        frames, speaking = [], False
        silence_blocks = speech_blocks = 0
        noise = 0.005
        max_blocks = int(15 / BLOCK_SECONDS)

        try:
            stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                                    blocksize=BLOCK, device=self.device)
            stream.start()
        except Exception:
            log.exception("Could not open the microphone")
            return

        self._last_activity = time.time()             # the sleep timer starts now, not while the model was loading
        log.warning("Listener ready (%s)", "awake, listening for commands" if self.awake else "asleep, waiting for wake phrase")
        while not self._stop.is_set():
            data, _overflow = stream.read(BLOCK)
            block = data[:, 0]
            rms = float(np.sqrt(np.mean(block * block)))

            muted = self.muted or bool(self.mute_check and self.mute_check())

            if self.on_level:
                self.on_level(0.0 if muted else min(1.0, rms * 8))

            # Sleep timer
            if self.awake and not muted and time.time() - self._last_activity > self.conversation_timeout:
                self.sleep()

            if muted:
                frames, speaking, silence_blocks, speech_blocks = [], False, 0, 0
                pre_buffer.clear()
                continue

            threshold = max(0.006, noise * 3)
            if rms > threshold:
                if not speaking:
                    speaking = True
                    frames = list(pre_buffer)
                    speech_blocks = 0
                    self._fire(self.on_speech_start)
                frames.append(block)
                speech_blocks += 1
                silence_blocks = 0
            else:
                noise = 0.98 * noise + 0.02 * rms          # track room noise
                if speaking:
                    frames.append(block)
                    silence_blocks += 1
                else:
                    pre_buffer.append(block)

            ended = speaking and (silence_blocks >= self.end_blocks or len(frames) >= max_blocks)
            if not ended:
                continue

            audio = np.concatenate(frames) if frames else None
            enough = speech_blocks >= 8                    # ignore clicks and coughs (< 0.25 s)
            if not enough:
                log.warning("Sound too short, ignored")
                self._fire(self.on_speech_abort)
            frames, speaking, silence_blocks, speech_blocks = [], False, 0, 0
            pre_buffer.clear()
            if audio is None or not enough:
                continue

            self._fire(self.on_speech_end)
            try:
                text = transcribe(audio)
            except Exception:
                log.exception("Transcription failed")
                self._fire(self.on_speech_abort)
                continue
            log.warning("Heard: %r (awake=%s)", text, self.awake)
            if text:
                self._handle_text(text)
            else:
                self._fire(self.on_speech_abort)

    def _fire(self, callback):
        if callback:
            try:
                callback()
            except Exception:
                log.exception("listener callback failed")

    def _handle_text(self, text: str):
        norm = _normalize(text)
        if not norm:
            return

        if not self.awake:
            for phrase in self.wake_phrases:
                idx = norm.find(phrase)
                if idx != -1:
                    self.awake = True
                    self._last_activity = time.time()
                    self.on_wake()
                    remainder = norm[idx + len(phrase):].strip()
                    remainder = re.sub(r"^candy\b", "", remainder).strip()
                    if remainder:                          # "wake up candy open notepad"
                        self.on_utterance(remainder)
                    return
            return                                         # not for Candy: discard

        if any(p in norm for p in SLEEP_PHRASES):
            self.sleep()
            return

        self._last_activity = time.time()
        self.on_utterance(text)