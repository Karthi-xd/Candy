"""The speaker. Sentences go in a queue; one thread turns them into audio while another plays
the previous one, so the next sentence is ready before the last one ends. stop() cuts in instantly."""
import logging
import queue
import threading
import time

import numpy as np
import sounddevice as sd

from . import config
from .engines import KokoroEngine, PiperEngine, Voice, VoiceNotInstalled
from .settings import Settings
from .text import clean_for_speech

logger = logging.getLogger(__name__)

_END = object()  # marks the end of one queued sentence's audio
SAMPLE_TEXT = "Hi, I'm Candy. This is how I'll sound when we talk."


class TTS:
    def __init__(self, settings: Settings | None = None, engines: dict | None = None):
        self.settings = settings or Settings.load()
        self._engines = engines or {"piper": PiperEngine(), "kokoro": KokoroEngine()}
        self._text_q: queue.Queue = queue.Queue()
        self._audio_q: queue.Queue = queue.Queue(maxsize=4)
        self._cond = threading.Condition()
        self._pending = 0          # sentences queued but not yet fully played (or dropped)
        self._generation = 0       # bumped by stop(): anything older is stale
        self._engine_lock = threading.Lock()
        self._threads_started = False
        self.first_audio_at: float | None = None
        self.last_error: str | None = None

    # -- choosing a voice -------------------------------------------------- #

    @property
    def voice(self) -> Voice:
        return Voice(self.settings.engine, self.settings.voice, self.settings.speaker)

    @property
    def muted(self) -> bool:
        return not self.settings.speak_replies

    def set_voice(self, voice: Voice, save: bool = False) -> None:
        """Switch voices. Raises VoiceNotInstalled (and keeps the old voice) if it can't load."""
        self.stop()
        with self._engine_lock:
            self._engines[voice.engine].load(voice)
        self.settings.engine, self.settings.voice, self.settings.speaker = voice.engine, voice.name, voice.speaker
        if save:
            self.settings.save()

    def set_speed(self, speed: float, save: bool = True) -> float:
        self.settings.speed = round(min(1.6, max(0.6, speed)), 2)
        if save:
            self.settings.save()
        return self.settings.speed

    def warm_up(self) -> None:
        """Load the chosen voice now (so the first reply isn't slow) and prime the engine."""
        with self._engine_lock:
            engine = self._engines[self.settings.engine]
            engine.load(self.voice)
            for _ in engine.synthesize("Ready.", self.settings.speed):
                pass

    # -- speaking ---------------------------------------------------------- #

    def say(self, text: str) -> None:
        """Queue text and return at once. The first audio starts as soon as it is ready."""
        if self.muted:
            return
        text = clean_for_speech(text)
        if not text:
            return
        self._start_threads()
        with self._cond:
            self._pending += 1
        self._text_q.put((text, self._generation))

    def speak(self, text: str) -> None:
        """Say it and wait until it has been spoken (the simple blocking form)."""
        self.say(text)
        self.wait()

    def wait(self, timeout: float | None = None) -> bool:
        with self._cond:
            return self._cond.wait_for(lambda: self._pending == 0, timeout)

    @property
    def speaking(self) -> bool:
        return self._pending > 0

    def stop(self) -> None:
        """Cut off the sentence being spoken and forget everything queued."""
        self._generation += 1
        for source in (self._text_q, self._audio_q):
            while True:
                try:
                    item = source.get_nowait()
                except queue.Empty:
                    break
                if source is self._text_q or (isinstance(item, tuple) and item[0] is _END):
                    self._finish_one()

    def _finish_one(self) -> None:
        with self._cond:
            self._pending = max(0, self._pending - 1)
            self._cond.notify_all()

    # -- the two worker threads --------------------------------------------- #

    def _start_threads(self) -> None:
        if self._threads_started:
            return
        self._threads_started = True
        for target in (self._synth_loop, self._play_loop):
            threading.Thread(target=target, daemon=True, name=f"candy-{target.__name__}").start()

    def _synth_loop(self) -> None:
        while True:
            text, generation = self._text_q.get()
            try:
                if generation == self._generation:
                    with self._engine_lock:
                        engine = self._engines[self.settings.engine]
                        for audio, rate in engine.synthesize(text, self.settings.speed):
                            if generation != self._generation:
                                break
                            self._audio_q.put((audio, rate, generation))
            except Exception as error:  # a bad sentence must not kill speech for the rest of the session
                logger.exception("speech synthesis failed")
                self.last_error = str(error)
            finally:
                self._audio_q.put((_END, 0, generation))

    def _play_loop(self) -> None:
        while True:
            audio, rate, generation = self._audio_q.get()
            if audio is _END:
                self._finish_one()
            elif generation == self._generation:
                try:
                    self._play(audio, rate, generation)
                except Exception as error:  # e.g. the speakers were unplugged
                    logger.exception("audio playback failed")
                    self.last_error = str(error)

    def _play(self, audio: np.ndarray, rate: int, generation: int) -> None:
        block = max(1, rate // 20)  # 50 ms: how quickly stop() can take effect
        with sd.OutputStream(samplerate=rate, channels=1, dtype="int16") as stream:
            for start in range(0, len(audio), block):
                if generation != self._generation:
                    stream.abort()
                    return
                if self.first_audio_at is None:
                    self.first_audio_at = time.perf_counter()
                stream.write(audio[start:start + block].reshape(-1, 1))

    # -- small sounds ------------------------------------------------------- #

    def chime(self, frequency: float = 880.0, milliseconds: int = 110) -> None:
        """A short soft tone meaning 'go ahead'. Played before the mic opens so it isn't recorded."""
        if not config.CHIMES or self.muted:
            return
        try:
            rate = 24000
            t = np.linspace(0, milliseconds / 1000, int(rate * milliseconds / 1000), endpoint=False)
            tone = np.sin(2 * np.pi * frequency * t) * np.hanning(len(t)) * 0.25
            sd.play(tone.astype(np.float32), rate, blocking=True)
        except Exception:
            logger.debug("chime failed", exc_info=True)


__all__ = ["TTS", "SAMPLE_TEXT", "Voice", "VoiceNotInstalled"]