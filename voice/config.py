"""Settings. Override any of them with environment variables (or .env)."""
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _env(name: str, default, cast=str):
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    try:
        return cast(raw)
    except ValueError:
        return default


def _flag(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    return default if raw is None else raw.strip().lower() not in {"0", "false", "no", "off"}


ROOT = Path(__file__).resolve().parent
MODELS = ROOT / "models"
DATA = ROOT / "data"
KOKORO_DIR = MODELS / "kokoro"
VOICEPRINT = DATA / "voiceprint.npz"
SETTINGS = DATA / "settings.json"
PIPER_CATALOG_CACHE = DATA / "piper_voices.json"

SAMPLE_RATE = 16000
SPEAKER_MODEL = MODELS / "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx"
VAD_MODEL = MODELS / "silero_vad.onnx"

# --- speech to text -------------------------------------------------------
# base.en is fast; small.en is noticeably better with accents but ~3x slower on CPU.
WHISPER_MODEL = _env("CANDY_WHISPER_MODEL", "base.en")
WHISPER_BEAM = _env("CANDY_WHISPER_BEAM", 1, int)

# --- listening ------------------------------------------------------------
VAD_THRESHOLD = _env("CANDY_VAD_THRESHOLD", 0.5, float)  # higher = ignores more background noise
END_SILENCE_SECONDS = _env("CANDY_END_SILENCE", 0.5, float)
MIN_SPEECH_SECONDS = _env("CANDY_MIN_SPEECH", 1.0, float)
MIN_RMS = _env("CANDY_MIN_RMS", 0.004, float)  # quieter than this is treated as noise
WAKE_WORD = _env("CANDY_WAKE_WORD", "candy").strip().lower()
FOLLOW_UP_SECONDS = _env("CANDY_FOLLOW_UP", 20.0, float)  # no wake word needed this long after a reply

# --- voice lock -----------------------------------------------------------
# Leave unset for the built-in default; set to override. Higher = stricter.
SPEAKER_THRESHOLD = _env("CANDY_SPEAKER_THRESHOLD", None, float)
DEFAULT_SPEAKER_THRESHOLD = 0.45
ENROLL_SECONDS = _env("CANDY_ENROLL_SECONDS", 90.0, float)  # more speech = a sturdier voiceprint

# --- speaking -------------------------------------------------------------
DEFAULT_PIPER_VOICE = _env("CANDY_PIPER_VOICE", "en_US-lessac-medium")
CHIMES = _flag("CANDY_CHIMES", True)  # short "go ahead" tone before Candy listens (push-to-talk)
