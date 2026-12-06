"""Speak while the model is still writing.

The agent emits its reply a few words at a time. This watches that stream, cuts it into
sentences, and hands each one to the speaker the moment it is complete, so Candy starts
talking after the first sentence instead of after the whole answer.
"""
import logging
import re

from .keys import key_pressed
from .text import pop_sentences, split_long

logger = logging.getLogger(__name__)

FIRST_CHUNK_MIN = 12    # speak the very first sentence as soon as it exists...
LATER_CHUNK_MIN = 45    # ...but merge short ones afterwards so speech doesn't sound choppy
CODE_NOTE = "I've put the code on screen."


def fan_out(*handlers):
    """One event callback that feeds several listeners; one failing never breaks the others."""
    def dispatch(event: dict):
        for handler in handlers:
            try:
                handler(event)
            except Exception:
                logger.exception("event handler failed")
    return dispatch


class SpeechStreamer:
    """Plug in as (part of) the agent's on_event callback."""

    def __init__(self, tts, interruptible: bool = True):
        self.tts = tts
        self.interruptible = interruptible
        self.begin_call()

    def begin_call(self) -> None:
        """Call before each agent.ask / approve_pending / reject_pending."""
        self._buffer = ""
        self._hold = ""
        self._round_streamed = False
        self._first = True
        self._silenced = False
        self.final_spoken = False   # did the final answer already go to the speaker?
        self.spoke_anything = False

    # -- agent events -------------------------------------------------------- #

    def __call__(self, event: dict) -> None:
        kind = event.get("type")
        if kind == "assistant_delta":
            self._poll_interrupt()
            self._round_streamed = True
            self._buffer += event.get("content", "")
            self._drain(final=False)
        elif kind == "assistant_message":
            if not self._round_streamed:  # non-streaming model: the whole reply arrives at once
                self._buffer += event.get("content", "")
            self._drain(final=True)
            self.final_spoken = True
        elif kind in {"tool_started", "confirmation_required", "error"}:
            self._drain(final=True)  # "Let me check that..." should be spoken before the tool runs

    def flush(self) -> None:
        self._drain(final=True)

    # -- internals ----------------------------------------------------------- #

    def _poll_interrupt(self) -> None:
        if self.interruptible and not self._silenced and key_pressed():
            self._silenced = True  # keep printing, stop talking, for the rest of this reply
            self.tts.stop()

    def _drain(self, final: bool) -> None:
        safe, self._buffer = self._split_code(self._buffer, final)
        sentences, remainder = pop_sentences(safe, final=final)
        self._buffer = remainder + self._buffer  # unfinished sentence stays in front of held-back code
        for sentence in sentences:
            for piece in split_long(sentence):
                self._queue(piece)
        if final:
            self._release()
            self._round_streamed = False
            self._first = True

    @staticmethod
    def _split_code(buffer: str, final: bool) -> tuple[str, str]:
        """Fenced code is never read aloud. Returns (text safe to speak, text to keep holding)."""
        out = ""
        while "```" in buffer:
            before, _, after = buffer.partition("```")
            out += before
            if "```" not in after:
                return (out, "```" + after) if not final else (out + f" {CODE_NOTE} ", "")
            _, _, buffer = after.partition("```")
            out += f" {CODE_NOTE} "
        return out + buffer, ""

    def _queue(self, sentence: str) -> None:
        self._hold = f"{self._hold} {sentence}".strip()
        minimum = FIRST_CHUNK_MIN if self._first else LATER_CHUNK_MIN
        if len(re.sub(r"\W", "", self._hold)) >= minimum:
            self._release()

    def _release(self) -> None:
        text, self._hold = self._hold, ""
        if not text.strip():
            return
        self._first = False
        self.spoke_anything = True
        if not self._silenced:
            self.tts.say(text)