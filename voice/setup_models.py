"""Download every model once:  python -m voice.setup_models"""
import subprocess
import sys
import urllib.request

from . import config

RELEASES = "https://github.com/k2-fsa/sherpa-onnx/releases/download"


def fetch(url, path):
    if path.exists():
        return
    print(f"Downloading {path.name}...")
    part = path.with_suffix(".part")
    urllib.request.urlretrieve(url, part)
    part.replace(path)  # never leave a half file behind under the real name


def main():
    config.MODELS.mkdir(parents=True, exist_ok=True)
    (config.ROOT / ".gitignore").write_text("models/\ndata/\n", encoding="utf-8")
    fetch(f"{RELEASES}/speaker-recongition-models/{config.SPEAKER_MODEL.name}", config.SPEAKER_MODEL)
    fetch(f"{RELEASES}/asr-models/silero_vad.onnx", config.VAD_MODEL)

    voice = config.MODELS / f"{config.PIPER_VOICE}.onnx"
    if not voice.exists():
        try:
            import piper_tts  # noqa: F401
            module = "piper_tts.download_voices"
        except ImportError:
            module = "piper.download_voices"
        subprocess.check_call([sys.executable, "-m", module, config.PIPER_VOICE,
                               "--download-dir", str(config.MODELS)])

    print(f"Preparing Whisper {config.WHISPER_MODEL}...")
    from .pipeline import WhisperSTT
    WhisperSTT()
    print("All models ready.")


if __name__ == "__main__":
    main()