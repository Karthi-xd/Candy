"""Text preparation for speech: cleaning, sentence splitting, numbers, pronunciation."""
import re
from pathlib import Path

# --------------------------------------------------------------------------- #
# Cleaning
# --------------------------------------------------------------------------- #

_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200d]+")


def clean_for_speech(text: str) -> str:
    """Turn chat-style markdown into something that sounds right out loud."""
    text = re.sub(r"```.*?```", " code shown on screen. ", text, flags=re.S)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"https?://\S+", "a link", text)
    text = re.sub(r"\b[A-Za-z]:\\[^\s]+", "a file path", text)
    text = _EMOJI.sub("", text)
    text = re.sub(r"^\s{0,3}#{1,6}\s*", "", text, flags=re.M)
    text = re.sub(r"^\s*[-*\u2022]\s+", "", text, flags=re.M)
    text = text.replace("&", " and ").replace("->", " to ").replace("\u2192", " to ")
    text = re.sub(r"(\d)\s*%", r"\1 percent", text)
    text = re.sub(r"(?<=\w)_(?=\w)", " ", text)  # snake_case -> snake case
    text = re.sub(r"[*_`#>|~]", "", text)
    return re.sub(r"\s+", " ", text).strip()


# --------------------------------------------------------------------------- #
# Sentence splitting (works on a growing stream of text)
# --------------------------------------------------------------------------- #

_ABBREVIATIONS = {
    "mr", "mrs", "ms", "dr", "prof", "sr", "jr", "vs", "etc", "e.g", "i.e", "approx",
    "no", "st", "inc", "ltd", "fig", "vol", "min", "max", "avg",
}
_CLOSERS = "\"')]\u201d\u2019"


def pop_sentences(buffer: str, final: bool = False) -> tuple[list[str], str]:
    """Split off every complete sentence. Returns (sentences, unfinished remainder).

    A trailing '.' is held back until the next character arrives, because "3." might be "3.5".
    With final=True the remainder is returned as a last sentence.
    """
    sentences, start, i = [], 0, 0
    while i < len(buffer):
        ch = buffer[i]
        if ch == "\n":
            if buffer[start:i].strip():
                sentences.append(buffer[start:i])
            start = i + 1
        elif ch in ".!?\u2026":
            j = i + 1
            while j < len(buffer) and (buffer[j] in ".!?\u2026" or buffer[j] in _CLOSERS):
                j += 1
            if j >= len(buffer):
                if not final:
                    break
            elif buffer[j].isspace():
                words = buffer[start:i].split()
                last = words[-1].lower().strip("(\"'") if words else ""
                is_abbr = ch == "." and (last in _ABBREVIATIONS or (len(last) == 1 and last.isalpha()))
                if not is_abbr:
                    sentences.append(buffer[start:j])
                    start = j
            i = j
            continue
        i += 1
    rest = buffer[start:]
    if final and rest.strip():
        sentences.append(rest)
        rest = ""
    return [s.strip() for s in sentences if s.strip()], rest


def split_long(sentence: str, limit: int = 200) -> list[str]:
    """Break a very long run-on at commas/semicolons so speech can start sooner."""
    if len(sentence) <= limit:
        return [sentence]
    parts, current = [], ""
    for piece in re.split(r"(?<=[,;:])\s+", sentence):
        if current and len(current) + len(piece) + 1 > limit:
            parts.append(current)
            current = piece
        else:
            current = f"{current} {piece}".strip()
    if current:
        parts.append(current)
    return parts


# --------------------------------------------------------------------------- #
# Numbers -> words (only needed by engines that cannot read digits)
# --------------------------------------------------------------------------- #

_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
         "fifteen sixteen seventeen eighteen nineteen").split()
_TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
_SCALES = [(10**9, "billion"), (10**6, "million"), (10**3, "thousand")]


def _below_thousand(n: int) -> str:
    words = []
    if n >= 100:
        words.append(f"{_ONES[n // 100]} hundred")
        n %= 100
    if n >= 20:
        words.append(_TENS[n // 10] + (f"-{_ONES[n % 10]}" if n % 10 else ""))
    elif n or not words:
        words.append(_ONES[n])
    return " ".join(words)


def int_to_words(n: int) -> str:
    if n < 0:
        return "minus " + int_to_words(-n)
    if n == 0:
        return "zero"
    words = []
    for size, name in _SCALES:
        if n >= size:
            words.append(f"{_below_thousand(n // size)} {name}")
            n %= size
    if n:
        words.append(_below_thousand(n))
    return " ".join(words)


def _year_to_words(n: int) -> str:
    high, low = divmod(n, 100)
    if low == 0:
        return int_to_words(n) if n % 1000 == 0 else f"{int_to_words(high)} hundred"
    if 2000 <= n <= 2009:
        return int_to_words(n)
    return f"{int_to_words(high)} {'oh ' + _ONES[low] if low < 10 else int_to_words(low)}"


def numbers_to_words(text: str) -> str:
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)  # 1,200 -> 1200

    def clock(m):
        hour, minute = int(m[1]), int(m[2])
        return int_to_words(hour) + ("" if minute == 0 else (" oh " if minute < 10 else " ") + int_to_words(minute))

    text = re.sub(r"\b(\d{1,2}):(\d{2})\b", clock, text)
    text = re.sub(
        r"\b(\d+)\.(\d+)\b",
        lambda m: f"{int_to_words(int(m[1]))} point {' '.join(_ONES[int(d)] for d in m[2])}",
        text,
    )

    def whole(m):
        n = int(m[0])
        if len(m[0]) == 4 and 1900 <= n <= 2099:
            return _year_to_words(n)
        return int_to_words(n) if len(m[0]) <= 12 else " ".join(_ONES[int(d)] for d in m[0])

    return re.sub(r"\b\d+\b", whole, text)


# --------------------------------------------------------------------------- #
# Pronunciation (Kokoro skips words that are not in its lexicon)
# --------------------------------------------------------------------------- #

# Brand names and acronyms Candy says a lot, respelled with words the lexicon knows.
RESPELL = {
    "spotify": "spot if eye", "whatsapp": "watts app", "wifi": "why fie", "gmail": "g mail",
    "github": "git hub", "gitlab": "git lab", "firefox": "fire fox", "vscode": "v s code",
    "chatgpt": "chat g p t", "onedrive": "one drive", "linkedin": "linked in", "youtube": "you tube",
    "cpu": "c p u", "gpu": "g p u", "usb": "u s b", "ssd": "s s d", "hdmi": "h d m i",
    "url": "u r l", "ui": "u i", "ai": "a i", "pdf": "p d f", "api": "a p i", "ram": "ram",
    "bluetooth": "blue tooth", "powershell": "power shell", "notepad": "note pad",
    "wordpad": "word pad", "pycharm": "pie charm", "ollama": "oh lama", "gemini": "gemini",
}


class Pronouncer:
    """Rewrites words an engine would drop, using only words its lexicon contains."""

    def __init__(self, lexicon_path: Path | None = None, extra: dict[str, str] | None = None):
        self.known: set[str] = set()
        if lexicon_path and Path(lexicon_path).exists():
            with open(lexicon_path, encoding="utf-8") as handle:
                self.known = {line.split(" ", 1)[0].lower() for line in handle}
        self.respell = {**RESPELL, **(extra or {})}

    def _fix(self, word: str) -> str:
        low = word.lower()
        if low in self.respell:
            return self.respell[low]
        if not self.known or low in self.known or not low.isalpha():
            return word
        if low.endswith("s") and low[:-1] in self.known:  # downloads -> download
            return word[:-1]
        for cut in range(len(low) - 3, 2, -1):  # firefox -> fire fox (longest first part wins)
            if low[:cut] in self.known and low[cut:] in self.known:
                return f"{word[:cut]} {word[cut:]}"
        camel = re.findall(r"[A-Z][a-z]+|[a-z]+|[A-Z]+(?![a-z])", word)
        if len(camel) > 1 and all(p.lower() in self.known for p in camel):
            return " ".join(camel)
        if word.isupper() and len(word) <= 5:  # unknown acronym -> spell it out
            return " ".join(word)
        return word

    def prepare(self, text: str) -> str:
        text = numbers_to_words(text)
        return re.sub(r"[A-Za-z][A-Za-z']*", lambda m: self._fix(m[0]), text)