"""Settings. Override any of them with environment variables (or .env)."""
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

ROOT = Path(__file__).resolve().parent
MODELS = ROOT / "models"
VOICEPRINT = ROOT / "data" / "voiceprint.npz"

SAMPLE_RATE = 16000
SPEAKER_MODEL = MODELS / "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx"
VAD_MODEL = MODELS / "silero_vad.onnx"

WHISPER_MODEL = os.getenv("CANDY_WHISPER_MODEL", "base.en")
PIPER_VOICE = os.getenv("CANDY_PIPER_VOICE", "en_US-lessac-medium")
SPEAKER_THRESHOLD = float(os.getenv("CANDY_SPEAKER_THRESHOLD", "0.45"))  # higher = stricter
MIN_SPEECH_SECONDS = float(os.getenv("CANDY_MIN_SPEECH", "1.0"))
END_SILENCE_SECONDS = float(os.getenv("CANDY_END_SILENCE", "0.8"))