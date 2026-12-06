"""Download every model once:  python -m voice.setup_models"""
import urllib.request

from . import config
from .engines import kokoro_installed
from .settings import Settings

RELEASES = "https://github.com/k2-fsa/sherpa-onnx/releases/download"


def fetch(url, path):
    if path.exists():
        return
    print(f"Downloading {path.name}...")
    part = path.with_suffix(".part")
    urllib.request.urlretrieve(url, part)
    part.replace(path)  # never leave a half file behind under the real name


def main():
    from .voices import download_kokoro, download_piper

    config.MODELS.mkdir(parents=True, exist_ok=True)
    gitignore = config.ROOT / ".gitignore"
    if not gitignore.exists():  # keeps models and your voiceprint out of git
        gitignore.write_text("models/\ndata/\n", encoding="utf-8")
    fetch(f"{RELEASES}/speaker-recongition-models/{config.SPEAKER_MODEL.name}", config.SPEAKER_MODEL)
    fetch(f"{RELEASES}/asr-models/silero_vad.onnx", config.VAD_MODEL)

    settings = Settings.load()  # fetch the voice you chose (or the default if you haven't yet)
    if settings.engine == "kokoro":
        if not kokoro_installed():
            download_kokoro()
    elif not (config.MODELS / f"{settings.voice}.onnx").exists():
        print(f"Downloading voice {settings.voice}...")
        download_piper(settings.voice)

    print(f"Preparing Whisper {config.WHISPER_MODEL}...")
    from .stt import WhisperSTT

    WhisperSTT()
    print("All models ready. Next: python -m voice.enroll   (then python -m voice)")
    print("Want a different voice for Candy?  python -m voice.voices")


if __name__ == "__main__":
    main()