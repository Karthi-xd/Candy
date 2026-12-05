"""Run from the project folder:  python -m voice   (add --hands-free to listen continuously)"""
import sys

from main import LivePrinter, check_dependencies, create_candy

from .audio import Microphone
from .pipeline import PiperTTS, WhisperSTT
from .session import VoiceSession
from .speaker import SpeakerVerifier


def main():
    hands_free = "--hands-free" in sys.argv
    check_dependencies()
    try:
        print("Loading voice models...")
        gate, mic, stt, tts = SpeakerVerifier(), Microphone(), WhisperSTT(), PiperTTS()
    except Exception as error:
        sys.exit(f"Voice setup failed: {error}")
    printer = LivePrinter()
    agent, _ = create_candy(on_event=printer)
    session = VoiceSession(agent, mic, gate, stt, tts, printer)

    print("\nCandy voice is ready. " + (
        "Just talk. Ctrl+C quits." if hands_free else "Enter to talk, or type. 'exit' quits."
    ))
    while True:
        try:
            if hands_free:
                session.voice_turn(timeout=None)
                continue
            text = input("\nEnter to talk> ").strip()
            if text.lower() in {"exit", "quit"}:
                break
            session.text_turn(text) if text else session.voice_turn()
        except (KeyboardInterrupt, EOFError):
            printer.finish()
            break
        except Exception as error:
            printer.finish()
            print(f"Candy error: {error}")


if __name__ == "__main__":
    main()