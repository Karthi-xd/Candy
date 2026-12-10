"""Instant commands.

The most common spoken commands do not need a language model: asking one to say the time, turn the
volume up or open Chrome costs several seconds for no benefit. `Reflex.handle(text)` recognises those
and runs the tool straight away. Anything it is not completely sure about returns None, and the
normal agent takes over exactly as before.

    "what time is it"            "volume up"            "set the brightness to 40"
    "what's the date"            "turn it down a bit"   "brighter"
    "how much battery is left"   "mute" / "unmute"      "next song" / "pause"
    "open Chrome"                "open YouTube"         "dark mode"
"""
from __future__ import annotations

import logging
import re
from datetime import datetime

log = logging.getLogger(__name__)

_NAME = r"(?:candy|kandy|candi|kandi|cindy|kendy|condi)"
_START = re.compile(
    rf"^(?:(?:hey|hi|ok|okay|yo)\s+)?(?:{_NAME}\s+)?(?:please\s+)?(?:(?:can|could|would|will)\s+you\s+)?"
    r"(?:please\s+)?(?:just\s+)?(?:i\s+(?:want|need)\s+you\s+to\s+)?(?:go\s+ahead\s+and\s+)?")
_END = re.compile(rf"\s+(?:please|for me|right now|now|thanks|thank you|{_NAME})$")

_UNITS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
          "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
          "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}


def _normalise(text: str) -> str:
    t = text.lower().replace("’", "'")
    t = re.sub(r"[^\w\s'%]", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    for _ in range(2):
        t = _START.sub("", t).strip()
    while True:
        shorter = _END.sub("", t).strip()
        if shorter == t:
            break
        t = shorter
    return t


def _number(text: str) -> int | None:
    """'50', 'fifty', 'seventy five' -> int."""
    text = text.replace("percent", "").replace("%", "").strip()
    if text.isdigit():
        return int(text)
    if text == "hundred" or text == "a hundred":
        return 100
    total, matched = 0, False
    for word in text.split():
        if word in _TENS:
            total, matched = total + _TENS[word], True
        elif word in _UNITS:
            total, matched = total + _UNITS[word], True
        else:
            return None
    return total if matched else None


# --------------------------------------------------------------------------- #
# phrase tables
# --------------------------------------------------------------------------- #

_TIME = re.compile(r"(?:what(?:'?s| is) the (?:current )?time(?: is it)?|what time is it|tell me the time|"
                   r"current time|the time|time|got the time|do you know the time)(?: now| currently)?")
_DATE = re.compile(r"(?:what(?:'?s| is) (?:the )?(?:today'?s )?date(?: today)?|what day is it(?: today)?|"
                   r"what(?:'?s| is) today|which day is it|today'?s date|the date|date today|date|tell me the date)")
_BOTH = re.compile(r"(?:(?:what(?:'?s| is) the )?(?:time and date|date and time)|what(?:'?s| is) the time and the date)")
_BATTERY = re.compile(r"(?:(?:what(?:'?s| is)|how(?:'?s| is)|check|show) (?:my |the )?)?battery"
                      r"(?: level| percentage| percent| status| life| left)*|"
                      r"how much (?:battery|charge)(?: is left| do i have| is there| left)?|"
                      r"(?:what(?:'?s| is) )?(?:my )?charge(?: level)?")

_MEDIA = [
    (re.compile(r"(?:play|pause|resume|continue|play pause|play or pause|play pause music|"
                r"(?:pause|resume|play|stop|continue) (?:the |my )?(?:music|song|video|track|playback|media|spotify))"),
     "play_pause", "Done."),
    (re.compile(r"(?:next|next song|next track|skip|skip song|skip this|skip track|skip this song|play next)"),
     "next", "Next track."),
    (re.compile(r"(?:previous|previous song|previous track|go back|last song|play previous|go back a song)"),
     "previous", "Previous track."),
]

_UP = {"up", "increase", "raise", "boost", "higher", "more", "bump", "louder", "brighter", "brighten"}
_DOWN = {"down", "decrease", "lower", "reduce", "drop", "less", "quieter", "softer", "dim", "dimmer", "darker"}
_MAX = {"max", "maximum", "full", "highest"}
_MIN = {"min", "minimum", "lowest"}

_VOLUME_NOUN = re.compile(r"\b(?:volume|sound|audio)\b")
_BRIGHT_NOUN = re.compile(r"\b(?:brightness|screen|display|backlight)\b")
_NOUNLESS_VOLUME = re.compile(r"(?:louder|quieter|softer|a (?:bit|little) (?:louder|quieter|softer)|"
                              r"(?:make it|turn it|bring it) (?:up|down|louder|quieter)|turn it (?:up|down) (?:a )?(?:bit|little)?)")
_NOUNLESS_BRIGHT = re.compile(r"(?:brighter|dimmer|a (?:bit|little) (?:brighter|dimmer)|make it (?:brighter|dimmer)|"
                              r"dim it|brighten it)")

_SITE_WORDS = {"youtube", "gmail", "google", "maps", "github", "reddit", "wikipedia", "netflix", "linkedin",
               "twitter", "facebook", "instagram", "amazon", "whatsapp web", "chatgpt", "drive", "calendar"}
_OPEN = re.compile(r"(?:open|launch|start|run|fire up)\s+(?:up\s+)?(?:the\s+)?(?P<name>[a-z0-9][a-z0-9 .+#'-]{0,38})")
_NOT_A_SIMPLE_OPEN = {"and", "then", "in", "on", "with", "search", "for", "to", "that", "which", "from", "my"}


class Reflex:
    def __init__(self, registry):
        self.registry = registry

    # ---- tool plumbing -----------------------------------------------------
    def _call(self, name: str, **arguments):
        """Runs a tool. Returns its result dict, or None if anything went wrong (the agent then takes over)."""
        if name not in self.registry:
            return None
        outcome = self.registry.execute_safe(name, arguments)
        if not outcome.get("ok"):
            log.warning("reflex %s failed: %s", name, outcome.get("error"))
            return None
        result = outcome.get("result")
        return result if isinstance(result, dict) else {"result": result}

    # ---- entry point ---------------------------------------------------------
    def handle(self, text: str) -> str | None:
        t = _normalise(text)
        if not t or len(t.split()) > 12:
            return None

        for step in (self._clock, self._battery, self._volume, self._brightness, self._media, self._theme, self._open):
            try:
                reply = step(t)
            except Exception:
                log.exception("reflex step failed")
                reply = None
            if reply:
                return reply
        return None

    # ---- time, date, battery ---------------------------------------------------
    def _clock(self, t: str) -> str | None:
        now = datetime.now()
        clock = now.strftime("%I:%M %p").lstrip("0")
        day = f"{now:%A}, {now:%B} {now.day}"
        if _BOTH.fullmatch(t):
            return f"It's {clock} on {day}."
        if _TIME.fullmatch(t):
            return f"It's {clock}."
        if _DATE.fullmatch(t):
            return f"It's {day}."
        return None

    def _battery(self, t: str) -> str | None:
        if not _BATTERY.fullmatch(t):
            return None
        info = self._call("get_battery")
        if info is None:
            return None
        if not info.get("has_battery"):
            return "This PC doesn't have a battery."
        percent = info["percent"]
        if info.get("plugged_in"):
            return f"Battery is at {percent} percent, and charging."
        left = info.get("minutes_left")
        if left:
            hours, minutes = divmod(left, 60)
            span = f"{hours} hour{'s' if hours != 1 else ''} {minutes} minutes" if hours else f"{minutes} minutes"
            return f"Battery is at {percent} percent, about {span} left."
        return f"Battery is at {percent} percent."

    # ---- volume and brightness ---------------------------------------------------
    @staticmethod
    def _intent(t: str, noun: re.Pattern, nounless: re.Pattern):
        """Returns (kind, n): kind is 'up' | 'down' | 'set' | 'max' | 'min', n is a number or None."""
        words = set(t.split())
        if noun.search(t):
            if len(t.split()) > 9:
                return None
        elif nounless.fullmatch(t):
            words |= {"up"} if re.search(r"louder|brighter|brighten|up", t) else {"down"}
        else:
            return None

        by = re.search(r"\bby (\w+(?: \w+)?)", t)
        to = re.search(r"\b(?:to|at)\s+(\w+(?: \w+)?)\s*(?:percent|%)?$", t)
        if not to and not (words & (_UP | _DOWN)):                  # "volume 50" means set it to 50
            to = re.search(r"\b(\d{1,3})\s*(?:percent|%)?$", t)
        if words & _MAX:
            return "max", None
        if words & _MIN:
            return "min", None
        if to and not by:
            n = _number(to.group(1))
            if n is not None:
                return "set", max(0, min(100, n))
        up, down = bool(words & _UP), bool(words & _DOWN)
        if up == down:
            return None
        step = 10
        if re.search(r"\b(?:bit|little|touch|notch|slightly)\b", t):
            step = 5
        elif re.search(r"\b(?:lot|much|way)\b", t):
            step = 25
        if by:
            n = _number(by.group(1))
            if n is not None:
                step = max(1, min(100, n))
        return ("up" if up else "down"), step

    def _volume(self, t: str) -> str | None:
        if re.fullmatch(r"(?:unmute(?: (?:the |my )?(?:volume|sound|audio|speakers|it))?)", t):
            done = self._call("set_master_volume", muted=False)
            return "Unmuted." if done else None
        if re.fullmatch(r"(?:mute|mute (?:the |my )?(?:volume|sound|audio|speakers|laptop|computer|pc|it|everything))", t):
            done = self._call("set_master_volume", muted=True)
            return "Muted." if done else None

        intent = self._intent(t, _VOLUME_NOUN, _NOUNLESS_VOLUME)
        if not intent:
            return None
        kind, n = intent
        current = self._call("set_master_volume")
        if current is None or "volume" not in current:
            return None
        now = int(current["volume"])
        target = {"max": 100, "min": 0, "set": n, "up": now + (n or 0), "down": now - (n or 0)}[kind]
        target = max(0, min(100, target))
        done = self._call("set_master_volume", volume=target, muted=False)
        return f"Volume {int(done.get('volume', target))} percent." if done else None

    def _brightness(self, t: str) -> str | None:
        intent = self._intent(t, _BRIGHT_NOUN, _NOUNLESS_BRIGHT)
        if not intent:
            return None
        kind, n = intent
        if kind == "set":
            done = self._call("set_brightness", level=n)
        elif kind == "max":
            done = self._call("set_brightness", level=100)
        elif kind == "min":
            done = self._call("set_brightness", level=5)
        else:
            done = self._call("set_brightness", change=(n or 10) if kind == "up" else -(n or 10))
        return f"Brightness {done['brightness']} percent." if done and "brightness" in done else None

    # ---- media, theme -----------------------------------------------------------------
    def _media(self, t: str) -> str | None:
        for pattern, action, reply in _MEDIA:
            if pattern.fullmatch(t):
                return reply if self._call("media_control", action=action) else None
        return None

    def _theme(self, t: str) -> str | None:
        match = re.fullmatch(r"(?:(?:switch|turn|change|go|set)(?: to| on)? )?(?:the )?(dark|light) (?:mode|theme)"
                             r"(?: on)?|(?:enable|activate) (dark|light) (?:mode|theme)", t)
        if not match:
            return None
        mode = match.group(1) or match.group(2)
        done = self._call("set_theme", mode=mode)
        return f"{mode.capitalize()} mode on." if done else None

    # ---- opening things -------------------------------------------------------------------
    def _open(self, t: str) -> str | None:
        match = _OPEN.fullmatch(t)
        if not match:
            return None
        name = match.group("name").strip()
        words = name.split()
        if not words or len(words) > 4 or _NOT_A_SIMPLE_OPEN & set(words):
            return None
        if name in _SITE_WORDS:
            done = self._call("open_site", site=name)
        else:
            done = self._call("launch_application", target=name)           # fails quietly if ambiguous or unknown
        return f"Opening {name}." if done is not None else None