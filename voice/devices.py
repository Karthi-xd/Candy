"""Pick your microphone and speakers:  python -m voice.devices

A wrong default device is the most common reason a voice assistant 'barely works'.
"""
import numpy as np
import sounddevice as sd

from . import config
from .audio import rms
from .settings import Settings


def _list(kind: str) -> list[tuple[int, str]]:
    key = "max_input_channels" if kind == "input" else "max_output_channels"
    api = sd.default.hostapi  # Windows lists each device once per audio API; stick to the default one
    return [(i, d["name"]) for i, d in enumerate(sd.query_devices()) if d[key] > 0 and d["hostapi"] == api]


def _choose(kind: str, current) -> int | str | None:
    devices = _list(kind)
    default = sd.default.device[0 if kind == "input" else 1]
    print(f"\n{'Microphones' if kind == 'input' else 'Speakers'}:")
    for index, name in devices:
        mark = "  <- current" if index == (current if current is not None else default) else ""
        print(f"  {index:2}  {name}{mark}")
    raw = input("Number to use (Enter = keep current): ").strip()
    return int(raw) if raw.isdigit() and int(raw) in {i for i, _ in devices} else current


def _mic_test(device) -> None:
    print("Speak normally for 3 seconds...")
    try:
        recording = sd.rec(3 * config.SAMPLE_RATE, samplerate=config.SAMPLE_RATE, channels=1,
                           dtype="float32", device=device, blocking=True)
    except Exception as error:
        print(f"  Couldn't record from that device: {error}")
        return
    level = rms(recording[:, 0])
    bar = "#" * min(40, int(level * 400))
    verdict = ("too quiet: move closer or raise the mic level in Windows sound settings" if level < config.MIN_RMS * 3
               else "good level")
    print(f"  [{bar:<40}] {verdict}")


def main():
    settings = Settings.load()
    settings.input_device = _choose("input", settings.input_device)
    _mic_test(settings.input_device)
    settings.output_device = _choose("output", settings.output_device)
    try:
        tone = (np.sin(2 * np.pi * 660 * np.linspace(0, 0.4, 9600)) * 0.2).astype(np.float32)
        sd.play(tone, 24000, device=settings.output_device, blocking=True)
    except Exception as error:
        print(f"  Couldn't play to that device: {error}")
    settings.save()
    print("\nSaved.")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled.")