"""Teach Candy your voice with a minute or two of normal talking:  python -m voice.enroll
(change the length with --seconds 120)

No script to read, nothing to tune. Talk about anything. Run with --add later to teach it a
second microphone or a different room (it merges with what Candy already knows).
"""
import argparse
import sys

import numpy as np

from . import config
from .audio import Microphone, apply_devices
from .settings import Settings
from .speaker import Embedder, SpeakerVerifier, dominant_cluster, save_voiceprint

IDEAS = (
    "Talk the way you normally do to Candy: tell her about your day, describe what is on your desk,\n"
    "or just read something nearby out loud (an article, a book, your messages). Vary your tone a little;\n"
    "no need to be careful. Pauses are fine: only the time you are actually speaking counts."
)
MIN_CLIP_SECONDS = 1.0
MIN_MAIN_SPEAKER = 0.75  # at least this share of the recording must be one consistent voice


def _bar(done: float, total: float) -> str:
    filled = int(20 * min(done, total) / total)
    return f"\r  [{'#' * filled}{'-' * (20 - filled)}] keep talking..." if done < total else f"\r  [{'#' * 20}] got it!          \n"


def record(mic: Microphone, seconds: float) -> list[np.ndarray]:
    """Collect `seconds` of actual speech (silence doesn't count)."""
    clips, total = [], 0.0
    print(_bar(0, seconds), end="", flush=True)
    stream = mic.segments()
    try:
        for clip in stream:
            if len(clip) < MIN_CLIP_SECONDS * config.SAMPLE_RATE:
                continue
            clips.append(clip)
            total += len(clip) / config.SAMPLE_RATE
            print(_bar(total, seconds), end="", flush=True)
            if total >= seconds:
                break
    finally:
        stream.close()
    return clips


def build_embeddings(embedder: Embedder, clips: list[np.ndarray]) -> tuple[list[np.ndarray], float]:
    """Embeddings of the main voice in the recording, and what share of the recording that voice was."""
    embeddings = [e for clip in clips for e in embedder.embed_windows(clip)]
    if not embeddings:
        return [], 0.0
    mask = dominant_cluster(embeddings)  # also drops a cough or someone else chiming in
    return [e for e, keep in zip(embeddings, mask) if keep], float(mask.mean())


def run(mic: Microphone, embedder: Embedder, add: bool = False, debug: bool = False,
        seconds: float | None = None) -> bool:
    seconds = seconds or config.ENROLL_SECONDS
    print(f"\n{IDEAS}\n")
    while True:
        input(f"Press Enter, then talk for about {int(seconds)} seconds...")
        embeddings, share = build_embeddings(embedder, record(mic, seconds))
        if len(embeddings) < 4:
            print("  That was too quiet or too short. Check your microphone and try again.\n")
            continue
        if debug:
            print(f"  (debug) main voice was {share:.0%} of the recording")
        if share < MIN_MAIN_SPEAKER:
            print("  That recording sounded inconsistent (background voices or noise?). Let's redo it.\n")
            continue
        break

    save_voiceprint(embeddings, merge=add)
    return self_check(mic, embedder, debug)


def self_check(mic: Microphone, embedder: Embedder, debug: bool = False) -> bool:
    """One more sentence, verified silently: you only ever see pass or fail."""
    verifier = SpeakerVerifier(embedder=embedder)
    input("\nQuick test: press Enter and say anything once more...")
    audio = mic.listen(timeout=10)
    if audio is None:
        print("Didn't hear anything, but your voice is saved. Try `python -m voice` to test it.")
        return True
    verdict = verifier.check(audio, in_conversation=True)
    if debug:
        print(f"  (debug) {verdict.reason}")
    if verdict.allowed:
        print("Candy recognises your voice. All set.")
        return True
    print(
        "That didn't match as well as it should. Try again closer to the mic in a quieter room:\n"
        "  python -m voice.enroll"
    )
    return False


def main():
    parser = argparse.ArgumentParser(description="Teach Candy your voice.")
    parser.add_argument("--add", action="store_true", help="add to your existing voiceprint instead of replacing it")
    parser.add_argument("--seconds", type=float, default=None, help="how long to record (default 90)")
    parser.add_argument("--debug", action="store_true", help="show technical details")
    args = parser.parse_args()
    apply_devices(Settings.load())
    print("Loading...")
    try:
        mic, embedder = Microphone(), Embedder()
    except Exception as error:
        sys.exit(f"Voice setup failed: {error}\nHave you run: python -m voice.setup_models ?")
    try:
        run(mic, embedder, add=args.add, debug=args.debug, seconds=args.seconds)
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled. Nothing was changed.")


if __name__ == "__main__":
    main()