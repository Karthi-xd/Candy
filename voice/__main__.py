"""Run from the project folder:
    python -m voice                 push-to-talk (Enter to talk, or type)
    python -m voice --hands-free    always listening; start with "Candy, ..."
    python -m voice --debug         also show what the voice lock and microphone decided
"""
import argparse
import sys

from main import LivePrinter, check_dependencies, create_candy

from . import config
from .audio import Microphone, apply_devices
from .engines import VoiceNotInstalled
from .session import VoiceSession
from .settings import Settings
from .speaker import Embedder, SpeakerVerifier
from .streaming import SpeechStreamer, fan_out
from .stt import WhisperSTT
from .tts import TTS


def load_voice(tts: TTS) -> None:
    """Load the chosen voice; if it isn't there, let the user pick one instead of crashing."""
    try:
        tts.warm_up()
    except VoiceNotInstalled as error:
        print(f"{error}\nLet's choose a voice.")
        from .voices import pick

        pick(tts)
        tts.warm_up()


def main():
    parser = argparse.ArgumentParser(description="Talk to Candy.")
    parser.add_argument("--hands-free", action="store_true", help="listen continuously")
    parser.add_argument("--debug", action="store_true", help="show voice-lock and timing details")
    parser.add_argument("--mute", action="store_true", help="text replies only, for this run")
    args = parser.parse_args()

    check_dependencies()
    settings = Settings.load()
    apply_devices(settings)
    if args.mute:
        settings.speak_replies = False
    try:
        print("Loading voice models...")
        mic, embedder = Microphone(), Embedder()
        if not config.VOICEPRINT.exists():
            from . import enroll

            if input("Candy doesn't know your voice yet. Teach it now (about a minute or two of talking)? [Y/n] ").strip().lower() in {"", "y", "yes"}:
                enroll.run(mic, embedder, debug=args.debug)
            else:
                sys.exit("Voice commands need a voiceprint. Run: python -m voice.enroll")
        gate = SpeakerVerifier(embedder=embedder)
        stt = WhisperSTT()
        tts = TTS(settings)
        load_voice(tts)
    except (RuntimeError, OSError) as error:
        sys.exit(f"Voice setup failed: {error}")

    printer = LivePrinter()
    speech = SpeechStreamer(tts)
    agent, _ = create_candy(on_event=fan_out(printer, speech))
    session = VoiceSession(agent, mic, gate, stt, tts, printer, speech,
                           hands_free=args.hands_free, debug=args.debug)

    print("\nCandy voice is ready.")
    if args.hands_free:
        print(f'Say "{config.WAKE_WORD.title()}, ..." to get her attention; after a reply you can keep talking '
              f"for {config.FOLLOW_UP_SECONDS:.0f}s without it. Ctrl+C quits.")
    else:
        print("Enter to talk, or just type. /help for commands, 'exit' to quit. Any key stops Candy mid-sentence.")
    if settings.voice == config.DEFAULT_PIPER_VOICE and settings.engine == "piper" and not config.SETTINGS.exists():
        print("Tip: type /voice to choose a different voice for Candy.")

    try:
        while True:
            try:
                if args.hands_free:
                    session.voice_turn(timeout=None)
                    continue
                line = input("\nEnter to talk> ").strip()
                if line.lower() in {"exit", "quit"}:
                    break
                if line.startswith("/"):
                    session.command(line)
                elif line:
                    session.handle_text(line)
                else:
                    session.voice_turn()
            except (KeyboardInterrupt, EOFError):
                break
            except Exception as error:
                tts.stop()
                printer.finish()
                print(f"Candy error: {error}")
    finally:
        tts.stop()
        printer.finish()
        gate.save()  # keep what the voice lock learned today


if __name__ == "__main__":
    main()