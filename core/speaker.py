"""Candy's voice (Windows built-in speech, works offline).

Text is fed in as it streams from the model; every finished sentence is spoken straight
away, so Candy starts talking before the whole answer has been written.

Needs: pip install pyttsx3
"""
import logging
import queue
import re
import threading
import time

log = logging.getLogger(__name__)

# Voices are tried in this order; the first whose name contains one of these words is used.
VOICE_PREFERENCE = ("zira", "aria", "jenny", "hazel", "susan", "female")
SPEECH_RATE = 172                 # words per minute (default is about 200)
TAIL_SECONDS = 0.6                # keep the mic muted a moment after the last word, so Candy never hears her own echo

_SENTENCE = re.compile(r"(.+?[.!?]+[\"')\]]*(?:\s+|$)|.+?\n)", re.S)


def clean_for_speech(text: str) -> str:
    text = re.sub(r"https?://\S+", "link", text)
    text = re.sub(r"[*_`#>~|]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


class Speaker:
    def __init__(self, on_speaking=None):
        self.on_speaking = on_speaking          # called with True when speech starts, False when it all ends
        self._queue = queue.Queue()
        self._buffer = ""
        self._pending = 0
        self._quiet_until = 0.0
        self._lock = threading.Lock()
        self._announced = False
        threading.Thread(target=self._run, name="candy-voice", daemon=True).start()

    @property
    def busy(self) -> bool:
        return self._pending > 0 or time.time() < self._quiet_until

    # ---- feeding text -------------------------------------------------------
    def feed(self, chunk: str):
        """Add streamed text; complete sentences are spoken immediately."""
        self._buffer += chunk or ""
        last_end = 0
        for match in _SENTENCE.finditer(self._buffer):
            self._enqueue(match.group(0))
            last_end = match.end()
        self._buffer = self._buffer[last_end:]

    def flush(self):
        """The answer is complete: speak whatever is left."""
        rest, self._buffer = self._buffer, ""
        self._enqueue(rest)

    def say(self, text: str):
        """Speak a complete piece of text in one go."""
        self._buffer = ""
        self._enqueue(text)

    def _enqueue(self, text: str):
        text = clean_for_speech(text)
        if not text:
            return
        with self._lock:
            self._pending += 1
        self._announce(True)
        self._queue.put(text)

    # ---- speaking thread ----------------------------------------------------
    def _announce(self, speaking: bool):
        if speaking == self._announced:
            return
        self._announced = speaking
        if self.on_speaking:
            try:
                self.on_speaking(speaking)
            except Exception:
                log.exception("on_speaking callback failed")

    def _run(self):
        try:
            try:
                import pythoncom
                pythoncom.CoInitialize()
            except Exception:
                pass
            import pyttsx3

            engine = pyttsx3.init()
            engine.setProperty("rate", SPEECH_RATE)
            try:
                voices = engine.getProperty("voices")
                for hint in VOICE_PREFERENCE:
                    match = next((v for v in voices if hint in (v.name or "").lower()), None)
                    if match:
                        engine.setProperty("voice", match.id)
                        break
            except Exception:
                log.exception("Could not choose a voice")
        except Exception:
            log.exception("Voice disabled (pip install pyttsx3)")
            engine = None

        while True:
            text = self._queue.get()
            try:
                if engine is not None:
                    engine.say(text)
                    engine.runAndWait()
            except Exception:
                log.exception("Speech failed")
            finally:
                with self._lock:
                    self._pending -= 1
                    remaining = self._pending
                self._quiet_until = time.time() + TAIL_SECONDS
                if remaining == 0:
                    time.sleep(TAIL_SECONDS)
                    if self._pending == 0:
                        self._announce(False)

