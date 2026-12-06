"""Two small language helpers that run before anything is sent to the agent:
the wake word ("Candy, ...") and local voice commands ("talk slower")."""
import re
from difflib import SequenceMatcher

from . import config

_GREETING = r"(?:(?:hey|hi|hello|okay|ok|yo)[,.!\s]+)?"
_ALIASES = {"kandy", "candi", "kandi", "cindy", "kendy", "condi"}  # what Whisper writes for "Candy"


def _is_wake(word: str, wake: str) -> bool:
    word = word.lower()
    return word == wake or word in _ALIASES or SequenceMatcher(None, word, wake).ratio() >= 0.8


def strip_wake_word(text: str, wake: str = config.WAKE_WORD) -> tuple[bool, str]:
    """(was Candy addressed by name, the text without the name). Matches at the start or the end."""
    lead = re.match(rf"^\s*{_GREETING}([A-Za-z']+)[,.!:?\s]*", text, re.I)
    if lead and _is_wake(lead.group(1), wake):
        return True, text[lead.end():].strip()
    tail = re.search(r"[,.\s]+([A-Za-z']+)[.!?\s]*$", text)
    if tail and _is_wake(tail.group(1), wake):
        return True, text[:tail.start()].strip().rstrip(",")
    return False, text.strip()


# --------------------------------------------------------------------------- #
# Local commands: things about Candy's own voice that never need the agent.
# --------------------------------------------------------------------------- #

_DISMISS = {
    "stop", "stop it", "stop talking", "be quiet", "quiet", "never mind", "nevermind", "forget it",
    "that's all", "that is all", "nothing", "cancel that",
}
_THANKS = {"thanks", "thank you", "thanks candy", "thank you candy", "cheers"}


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w' ]", " ", text.lower())).strip()


def match_local(text: str):
    """Returns (command, argument) or None. Pure: it only reads the text."""
    plain = _plain(text)
    plain = re.sub(r"^please ", "", plain)
    if plain in _DISMISS:
        return "dismiss", None
    if plain in _THANKS:
        return "thanks", None
    if re.fullmatch(r"(?:talk|speak|read)(?: a bit| a little| much)? (?:faster|quicker)|speed up", plain):
        return "faster", None
    if re.fullmatch(r"(?:talk|speak|read)(?: a bit| a little| much)? slower|slow down", plain):
        return "slower", None
    # Needs the word "voice" so "switch to Chrome" still goes to the agent.
    named = (re.fullmatch(r"(?:switch|change)(?: your)? voice to (.+)", plain)
             or re.fullmatch(r"use (?:the )?(.+?) voice", plain))
    if named:
        return "voice", named.group(1).strip()
    return None