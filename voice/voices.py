"""Choose Candy's voice:  python -m voice.voices     (or type /voice while talking to Candy)

Two voice families:
  Kokoro  very natural; 28 English voices; one 130 MB download; wants a reasonably fast CPU
  Piper   light and fast; dozens of voices in many languages; 15-110 MB each, downloaded when you pick one
Every voice is previewed out loud before you commit, and your choice is remembered.
"""
import json
import logging
import shutil
import sys
import tarfile
import urllib.request
from pathlib import Path

from . import config
from .audio import apply_devices
from .engines import KOKORO_FILES, KOKORO_IDS, KOKORO_URL, KOKORO_VOICES, Voice, VoiceNotInstalled, kokoro_installed
from .settings import Settings
from .tts import SAMPLE_TEXT, TTS

logger = logging.getLogger(__name__)
PAGE = 14
RECOMMENDED = {"af_heart", "af_bella", "bf_emma", "am_adam"}
_QUALITY_ORDER = {"high": 0, "medium": 1, "low": 2, "x_low": 3}


# --------------------------------------------------------------------------- #
# Finding and downloading voices
# --------------------------------------------------------------------------- #

def installed_piper() -> list[Voice]:
    found = []
    for model in sorted(config.MODELS.glob("*.onnx")):
        if model.with_suffix(".onnx.json").exists() and not model.name.startswith(("silero", "3dspeaker")):
            found.append(Voice("piper", model.stem))
    return found


def piper_speakers(name: str) -> dict[str, int]:
    """Named speakers of a multi-speaker Piper voice ({} for single-speaker voices)."""
    try:
        meta = json.loads((config.MODELS / f"{name}.onnx.json").read_text(encoding="utf-8"))
        return meta.get("speaker_id_map") or {}
    except (OSError, ValueError):
        return {}


def describe(voice: Voice) -> str:
    if voice.engine == "kokoro":
        for _, name, label, accent, gender in KOKORO_VOICES:
            if name == voice.name:
                return f"{label} ({accent}, {gender}) - Kokoro"
    parts = voice.name.split("-")
    base = f"{parts[1]} ({parts[0]}, {parts[-1]})" if len(parts) >= 3 else voice.name
    return f"{base} - Piper" + (f", speaker {voice.speaker}" if voice.speaker is not None else "")


def find_voice(query: str) -> Voice | None:
    """'emma', 'adam', 'lessac' -> an installed voice, for 'switch your voice to Emma'."""
    query = query.strip().lower()
    if not query:
        return None
    if kokoro_installed():
        for _, name, label, *_ in KOKORO_VOICES:
            if query in {label.lower(), name}:
                return Voice("kokoro", name)
    for voice in installed_piper():
        if query in voice.name.lower().split("-")[1:2] or query == voice.name.lower():
            return voice
    return None


def piper_catalog() -> dict:
    """Piper's list of every voice; cached so the picker still lists them offline."""
    try:
        try:
            from piper_tts.download_voices import get_voices
        except ImportError:
            from piper.download_voices import get_voices
        catalog = get_voices()
        config.PIPER_CATALOG_CACHE.parent.mkdir(parents=True, exist_ok=True)
        config.PIPER_CATALOG_CACHE.write_text(json.dumps(catalog), encoding="utf-8")
        return catalog
    except Exception:
        try:
            return json.loads(config.PIPER_CATALOG_CACHE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}


def piper_size_mb(info: dict) -> float:
    return sum(f.get("size_bytes", 0) for path, f in (info.get("files") or {}).items() if path.endswith(".onnx")) / 1e6


def download_piper(name: str) -> None:
    try:
        from piper_tts.download_voices import download_voice
    except ImportError:
        from piper.download_voices import download_voice
    config.MODELS.mkdir(parents=True, exist_ok=True)
    download_voice(name, config.MODELS)


def download_kokoro() -> None:
    config.KOKORO_DIR.mkdir(parents=True, exist_ok=True)
    archive = config.MODELS / "kokoro.tar.bz2"
    print("Downloading the Kokoro voices (about 130 MB, one time)...")

    def progress(blocks, size, total):
        if total > 0:
            print(f"\r  {min(100, blocks * size * 100 // total)}%", end="", flush=True)

    try:
        urllib.request.urlretrieve(KOKORO_URL, archive, progress)
        print("\n  Unpacking...")
        wanted = set(KOKORO_FILES) | {"LICENSE"}
        with tarfile.open(archive, "r:bz2") as bundle:
            for member in bundle:
                relative = Path(member.name).parts[1:]  # drop the archive's top folder
                if not member.isfile() or not relative:
                    continue
                if (len(relative) == 1 and relative[0] in wanted) or relative[0] == "espeak-ng-data":
                    target = config.KOKORO_DIR.joinpath(*relative)
                    if config.KOKORO_DIR.resolve() not in target.resolve().parents:
                        continue  # never write outside the voices folder
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with bundle.extractfile(member) as source, open(target, "wb") as out:
                        shutil.copyfileobj(source, out)
    finally:
        archive.unlink(missing_ok=True)


# --------------------------------------------------------------------------- #
# The picker
# --------------------------------------------------------------------------- #

class Picker:
    def __init__(self, tts: TTS):
        self.tts = tts
        self.settings = tts.settings
        self.start = tts.voice
        self.speed_changed = False

    # small helpers
    @staticmethod
    def _ask(prompt: str) -> str:
        return input(prompt).strip().lower()

    def _preview(self, voice: Voice) -> bool:
        """Make the voice usable (download if needed) and say the sample. False if that failed."""
        try:
            if voice.engine == "kokoro" and not kokoro_installed():
                if self._ask("These voices need a one-time 130 MB download. Download now? [y/N] ") != "y":
                    return False
                download_kokoro()
            if voice.engine == "piper" and not (config.MODELS / f"{voice.name}.onnx").exists():
                print(f"Downloading {voice.name}...")
                download_piper(voice.name)
            print("  Loading voice...")
            self.tts.set_voice(voice)
            self.tts.speak(SAMPLE_TEXT)
            if self.tts.last_error:
                print(f"  (Could not play audio: {self.tts.last_error})")
                self.tts.last_error = None
            return True
        except (VoiceNotInstalled, OSError, RuntimeError) as error:
            print(f"  Couldn't use that voice: {error}")
            return False
        except Exception as error:  # a download failing (offline, 404) must not crash the menu
            logger.exception("voice preview failed")
            print(f"  Couldn't use that voice: {error}")
            return False

    def _commit(self, voice: Voice) -> bool:
        """Preview, then ask. True once the user has chosen it."""
        while True:
            if not self._preview(voice):
                return False
            answer = self._ask("  Use this voice? [Enter = yes, r = hear again, n = pick another] ")
            if answer in {"", "y", "yes"}:
                self.settings.save()
                print(f"  Saved: Candy will now speak as {describe(voice)}.")
                return True
            if answer != "r":
                return False

    # menus
    def run(self) -> None:
        print(f"\nCandy's voice is {describe(self.start)}, speed {self.settings.speed:.1f}x.")
        while True:
            print("\n  1  Kokoro: natural-sounding, 28 English voices" + ("" if kokoro_installed() else "  (130 MB download)"))
            print("  2  Piper: fast and light, many voices and languages")
            print("  3  Speaking speed")
            print("  q  Done")
            choice = self._ask("> ")
            if choice == "1":
                if self._kokoro_menu():
                    return
            elif choice == "2":
                if self._piper_menu():
                    return
            elif choice == "3":
                self._speed_menu()
            elif choice in {"q", ""}:
                break
        self._restore()

    def _restore(self) -> None:
        """Left without choosing a new voice: go back to the one we started with (keeping a speed change)."""
        if self.tts.voice != self.start:
            try:
                self.tts.set_voice(self.start)
            except VoiceNotInstalled:
                pass
        if self.speed_changed:
            self.settings.save()

    def _kokoro_menu(self) -> bool:
        while True:
            print("\nKokoro voices (type a number to hear it, b = back):")
            for number, (_, name, label, accent, gender) in enumerate(KOKORO_VOICES, 1):
                star = "  <- recommended" if name in RECOMMENDED else ""
                print(f"  {number:2}  {label:<10} {accent:<9} {gender}{star}")
            choice = self._ask("> ")
            if choice in {"b", "q", ""}:
                return False
            if choice.isdigit() and 1 <= int(choice) <= len(KOKORO_VOICES):
                name = KOKORO_VOICES[int(choice) - 1][1]
                if self._commit(Voice("kokoro", name)):
                    return True

    def _piper_menu(self) -> bool:
        language, page = "en", 0
        print("\nLooking up Piper's voice list...")
        catalog = piper_catalog()
        installed = {v.name for v in installed_piper()}
        if not catalog:
            print("  (Offline: showing only the voices already downloaded.)")
            catalog = {v.name: {} for v in installed_piper()}
        while True:
            names = sorted(
                (n for n in catalog if n.lower().startswith(language.lower())),
                key=lambda n: (n.split("-")[0], n.split("-")[1] if "-" in n else n, _QUALITY_ORDER.get(n.rsplit("-", 1)[-1], 9)),
            )
            if not names:
                print(f"  No Piper voices for '{language}'.")
                language, page = "en", 0
                continue
            chunk = names[page * PAGE:(page + 1) * PAGE]
            print(f"\nPiper voices for '{language}'  (page {page + 1} of {(len(names) - 1) // PAGE + 1}):")
            for number, name in enumerate(chunk, 1):
                info = catalog[name]
                size = "installed" if name in installed else (f"{piper_size_mb(info):.0f} MB" if info else "")
                speakers = f", {info['num_speakers']} speakers" if info.get("num_speakers", 1) > 1 else ""
                print(f"  {number:2}  {name:<34} {size}{speakers}")
            print("  number = hear it   n/p = next/previous page   l = other language   b = back")
            choice = self._ask("> ")
            if choice in {"b", "q", ""}:
                return False
            if choice == "n":
                page = min(page + 1, (len(names) - 1) // PAGE)
            elif choice == "p":
                page = max(page - 1, 0)
            elif choice == "l":
                language, page = self._ask("  Language code (en, hi, fr, de, es, ...): ") or "en", 0
            elif choice.isdigit() and 1 <= int(choice) <= len(chunk):
                name = chunk[int(choice) - 1]
                if self._pick_piper(name, catalog.get(name, {})):
                    return True
                installed = {v.name for v in installed_piper()}

    def _pick_piper(self, name: str, info: dict) -> bool:
        speaker = None
        if info.get("num_speakers", 1) > 1 or piper_speakers(name):
            count = info.get("num_speakers") or len(piper_speakers(name))
            raw = self._ask(f"  This voice has {count} speakers. Which one? (0-{count - 1}, Enter = 0) ")
            speaker = int(raw) if raw.isdigit() and int(raw) < count else 0
        return self._commit(Voice("piper", name, speaker))

    def _speed_menu(self) -> None:
        raw = self._ask(f"  Speed from 0.6 (slow) to 1.6 (fast), now {self.settings.speed:.1f}: ")
        try:
            speed = self.tts.set_speed(float(raw), save=False)  # saved when you leave, with the voice you settle on
        except ValueError:
            return
        self.speed_changed = True
        print(f"  Speed set to {speed:.2f}x.")
        self._preview(self.tts.voice)


def pick(tts: TTS) -> None:
    try:
        Picker(tts).run()
    except (KeyboardInterrupt, EOFError):
        print("\nLeft the voice picker.")


def main():
    apply_devices(Settings.load())
    tts = TTS(Settings.load())
    pick(tts)
    tts.stop()


if __name__ == "__main__":
    main()