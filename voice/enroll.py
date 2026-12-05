"""Record your voiceprint:  python -m voice.enroll"""
from .audio import Microphone
from .speaker import Embedder, save_voiceprint
from . import config

SENTENCES = [
    "Candy, open Spotify and play my favourite playlist.",
    "Show me the system status and the battery level.",
    "Search YouTube for the latest videos about Python.",
    "Close the current tab and go back to my project.",
    "Set the volume to forty percent and check the internet.",
]


def main():
    mic, embedder, embeddings = Microphone(), Embedder(), []
    print("Use the mic you will use every day, in a quiet room.\n")
    for number, sentence in enumerate(SENTENCES, 1):
        while True:
            input(f"[{number}/{len(SENTENCES)}] Press Enter, then say:\n    {sentence}\n")
            audio = mic.listen(timeout=8)
            if audio is not None and len(audio) >= 1.5 * config.SAMPLE_RATE:
                embeddings.append(embedder.embed(audio))
                break
            print("That was too short or silent. Try again.\n")
    save_voiceprint(embeddings)
    print(f"\nVoiceprint saved to {config.VOICEPRINT}. Keep it private.")


if __name__ == "__main__":
    main()