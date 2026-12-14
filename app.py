"""Candy desktop app.

The window is just the orb and her name. All hearing and speaking is done by your own `voice/`
package, the same system as `python -m voice --hands-free`: the voice lock that only accepts you,
Whisper, the wake word "Candy", and the voice you chose (Emma).

    python app.py               open maximised
    pythonw app.py --minimized  start quietly in the taskbar (what auto-start uses)

Nothing is printed to a console. Everything goes to candy.log.
"""
import ctypes
import os
import queue
import re
import re
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ICON = ROOT / "candy.ico"

os.chdir(ROOT)                                   # .env and candy.log are found even when Windows starts Candy
sys.path.insert(0, str(ROOT))
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
# The window may use the microphone for the orb without asking, and the audio engine may start without a click
os.environ.setdefault(
    "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS",
    "--use-fake-ui-for-media-stream --autoplay-policy=no-user-gesture-required",
)

# Nothing is printed to a console; it all goes to the log file
_logfile = open(ROOT / "candy.log", "a", encoding="utf-8", buffering=1)
sys.stdout = _logfile
sys.stderr = _logfile

import logging

log = logging.getLogger("candy.app")


def alert(message: str):
    """A normal Windows message box, for the few errors a person needs to see."""
    try:
        ctypes.windll.user32.MessageBoxW(None, message, "Candy", 0x10)
    except Exception:
        pass


class QuietPrinter:
    """Stands in for the terminal printer. The voice session only needs to know whether the reply streamed."""

    def __init__(self):
        self.active = False

    def __call__(self, event: dict):
        if event.get("type") == "assistant_delta":
            self.active = True

    def finish(self) -> bool:
        was_active, self.active = self.active, False
        return was_active


class Caption:
    """Sends Candy's reply to the window as text, so it appears under the orb as she speaks.
    Code is never shown (she doesn't read it out either)."""

    def __init__(self, send):
        self.send = send
        self.sent_any = False
        self.had_text = False
        self._in_code = False
        self._carry = ""
        self._got_delta = False

    def start(self):
        self.sent_any = self.had_text = self._in_code = self._got_delta = False
        self._carry = ""
        self.send({"type": "caption_start"})

    def end(self):
        self.send({"type": "caption_end"})

    def delta(self, text: str):
        text = self._carry + (text or "")
        self._carry = ""
        partial = re.search(r"`{1,2}$", text)                    # half of a ``` fence: wait for the rest
        if partial:
            self._carry, text = partial.group(0), text[:partial.start()]
        shown = []
        for index, part in enumerate(text.split("```")):
            if index:
                self._in_code = not self._in_code
            if part and not self._in_code:
                shown.append(part)
        shown = "".join(shown)
        if shown.strip():
            self.sent_any = self.had_text = True
            self.send({"type": "caption_delta", "text": shown})

    def __call__(self, event: dict):
        kind = event.get("type")
        if kind == "assistant_delta":
            self._got_delta = True
            self.delta(event.get("content", ""))
        elif kind == "assistant_message":
            if not self._got_delta:
                self.delta(event.get("content", ""))
            self._got_delta = False
            if self.sent_any:
                self.delta(" ")                                  # keeps the next round's words apart


class CandyApp:
    def __init__(self, minimized=False):
        from core.ui_bridge import UIBridge

        self.minimized = minimized
        self._needs_maximize = minimized
        self.window = None
        self.tts = None
        self.gate = None
        self._quitting = False
        self._stop = threading.Event()
        self.confirm = queue.Queue()
        self.ui = UIBridge(on_message=self._on_ui_message, on_show=self.show)

    # ---- messages from the window ------------------------------------------
    def _on_ui_message(self, data: dict):
        kind = data.get("type")
        if kind == "confirm_reply":
            self.confirm.put(bool(data.get("approved")))
        elif kind == "stop" and self.tts is not None and self.tts.speaking:
            self._stop.set()                                  # any key cuts Candy off, but only while she is talking

    def _stop_pressed(self) -> bool:
        """Replaces the terminal's 'was a key pressed?' check in voice/ (there is no terminal any more)."""
        if self._stop.is_set():
            self._stop.clear()
            return True
        return False

    # ---- window ----------------------------------------------------------------
    def show(self):
        if not self.window:
            return
        try:
            self.window.restore()
            if self._needs_maximize:
                self.window.maximize()
                self._needs_maximize = False
            self.window.show()
            self.window.on_top = True                          # to the front once, then behave normally
            self.window.on_top = False
        except Exception:
            log.exception("show failed")

    def quit(self):
        self._quitting = True
        try:
            if self.tts:
                self.tts.stop()
            if self.gate:
                self.gate.save()                               # keep what the voice lock learned
        except Exception:
            log.exception("cleanup failed")
        if self.window:
            try:
                self.window.destroy()
                return
            except Exception:
                pass
        os._exit(0)

    def _on_started(self):
        """Give the window Candy's own icon instead of Python's."""
        try:
            for _ in range(100):                               # the native window appears a moment after start
                if getattr(self.window, "native", None) is not None:
                    break
                time.sleep(0.1)
            from ctypes import wintypes

            hwnd = int(self.window.native.Handle.ToInt64())
            user32 = ctypes.windll.user32
            user32.LoadImageW.restype = wintypes.HANDLE
            user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            for size, which in ((48, 1), (16, 0)):             # ICON_BIG, ICON_SMALL
                icon = user32.LoadImageW(None, str(ICON), 1, size, size, 0x10)
                if icon:
                    user32.SendMessageW(hwnd, 0x80, which, int(icon))   # WM_SETICON
        except Exception:
            log.exception("Could not set the window icon")

    # ---- approvals: say "yes, go ahead" or "no", or use the card ----------------------------
    def _approve(self, prompt: str) -> bool:
        while not self.confirm.empty():
            self.confirm.get_nowait()
        self.show()
        self.ui.send({"type": "confirm", "prompt": f"{prompt}  Say “yes, go ahead” or “no”."})
        deadline = time.monotonic() + 60
        try:
            while time.monotonic() < deadline and not self._quitting:
                try:
                    return self.confirm.get_nowait()                # clicked
                except queue.Empty:
                    pass
                try:
                    answer = self._hear_answer()                    # spoken
                except Exception:
                    log.exception("could not listen for the answer")
                    time.sleep(1)
                    continue
                if answer is not None:
                    return answer
            return False                                            # no answer means no
        finally:
            self.ui.send({"type": "confirm_cancel"})

    # ---- Candy's ears, voice and brain: your own voice/ package -----------------------
    def _fail(self, message: str):
        alert(message)
        self.quit()

    def _voice_loop(self):
        try:
            import voice.session as voice_session
            import voice.streaming as voice_streaming
            from main import create_candy
            from voice import config
            from voice.audio import Microphone, apply_devices
            from voice.engines import VoiceNotInstalled
            from voice.session import VoiceSession
            from voice.settings import Settings
            from voice.speaker import Embedder, SpeakerVerifier
            from voice.streaming import SpeechStreamer, fan_out
            from voice.stt import WhisperSTT
            from voice.tts import TTS
        except ImportError as error:
            log.exception("Missing package")
            return self._fail(f"Candy is missing a package:\n{error}\n\nRun:  pip install -r requirements-app.txt")

        try:
            settings = Settings.load()
            apply_devices(settings)

            if not config.VOICEPRINT.exists():
                return self._fail("Candy doesn't know your voice yet.\n\nOpen a terminal in the Candy folder and run:\n"
                                  "    python -m voice.enroll")

            mic, embedder = Microphone(), Embedder()
            self.gate = SpeakerVerifier(embedder=embedder)
            stt = WhisperSTT()
            self.tts = TTS(settings)
            try:
                self.tts.warm_up()
            except VoiceNotInstalled as error:
                return self._fail(f"{error}\n\nRun:  python -m voice.setup_models")

            printer = QuietPrinter()
            speech = SpeechStreamer(self.tts)
            caption = Caption(self.ui.send)
            agent, _windows = create_candy(on_event=fan_out(printer, speech, caption))

            # Smarter agent: everyday tools, current time and battery in every request, spoken-style answers
            from core import boost
            from core.reflex import Reflex
            from core import status

            added = boost.apply(agent)
            log.warning("Extra tools installed: %s", ", ".join(added) or "none")
            reflex = Reflex(agent.registry)

            def hear_answer():
                """True = yes, False = no, None = nothing usable. Only your voice counts."""
                audio = mic.listen(timeout=1)
                if audio is None:
                    return None
                verdict = self.gate.check(audio, in_conversation=True)
                if verdict.status != "accepted" or verdict.score < self.gate.floor + 0.05:
                    return None
                words = re.sub(r"[^a-z' ]|\bcandy\b", " ", stt.transcribe(audio).lower())
                words = " ".join(words.split())
                if re.search(r"\b(no|nope|don't|do not|cancel|stop)\b", words):
                    return False
                yes = r"yes|yeah|yep|yes please|(?:(?:yes|yeah|okay|ok) )?(?:go ahead|do it|confirm|close it)"
                return True if re.fullmatch(yes, words) else None

            self._hear_answer = hear_answer

            # No terminal: keys come from the window, approvals come from the card
            voice_session.key_pressed = self._stop_pressed
            voice_streaming.key_pressed = self._stop_pressed
            # Your voice lock already makes sure only YOU get through, so saying "Candy, ..." is optional.
            # To go back to needing her name, put CANDY_NEEDS_NAME=1 in your .env file.
            needs_name = os.environ.get("CANDY_NEEDS_NAME", "").strip().lower() in {"1", "true", "yes", "on"}
            session = VoiceSession(agent, mic, self.gate, stt, self.tts, printer, speech,
                                   approve=self._approve, hands_free=True,
                                   follow_up=config.FOLLOW_UP_SECONDS if needs_name else 1e9,
                                   debug="--quiet" not in sys.argv)   # writes what she heard and why into candy.log
            if not needs_name:
                session._last_active = time.monotonic()          # she is "in conversation" from the start, always

            # ---- instant commands, and the words under the orb -----------------------------
            original_text_turn = session.text_turn
            original_call = session._call
            original_reply_locally = session._reply_locally

            def text_turn(text):
                reply = status.command(text) or reflex.handle(text)                    # time, volume, brightness, open app ... no model needed
                if reply is not None:
                    agent.history.append({"role": "user", "content": text})
                    agent.history.append({"role": "assistant", "content": reply})
                    return session._reply_locally(reply)
                caption.start()
                try:
                    return original_text_turn(text)
                finally:
                    caption.end()

            def call(function, *args):
                caption.had_text = False
                if caption.sent_any:
                    caption.delta(" ")
                result = original_call(function, *args)
                response = result.get("response") if isinstance(result, dict) else None
                if response and not caption.had_text:            # errors, approvals and replies that were not streamed
                    caption.delta(response)
                return result

            def reply_locally(message):
                caption.start()
                caption.delta(message)
                try:
                    return original_reply_locally(message)
                finally:
                    caption.end()

            session.text_turn, session._call, session._reply_locally = text_turn, call, reply_locally
        except Exception as error:
            log.exception("Candy failed to start")
            return self._fail(f"Candy could not start:\n{error}\n\nDetails are in candy.log")

        log.warning("Candy is ready")
        while not self._quitting:
            try:
                session.voice_turn(timeout=None)               # waits for you; "Candy, ..." starts a request
            except Exception:
                log.exception("Voice turn failed")
                self.tts.stop()
                time.sleep(0.5)

    # ---- run ------------------------------------------------------------------------------
    def run(self):
        import webview

        # A second copy of Candy just brings the first one forward and exits
        if not self.ui.start(open_browser=False):
            self.ui.ask_existing_to_show()
            sys.exit(0)

        from core import status

        status.start(self.ui.send)                            # live data for the glass panels
        threading.Thread(target=self._voice_loop, name="candy-voice", daemon=True).start()

        self.window = webview.create_window(
            "Candy",
            f"http://{self.ui.host}:{self.ui.port}/",
            maximized=not self.minimized,
            minimized=self.minimized,
            min_size=(900, 600),
            background_color="#000000",
        )
        self.window.events.closing += lambda: setattr(self, "_quitting", True)

        webview.start(self._on_started)                          # private mode: nothing is cached between launches
        self.quit()


def main():
    try:
        # One taskbar identity for Candy, so Windows shows her icon and not Python's
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Candy.Assistant")
    except Exception:
        pass

    try:
        CandyApp(minimized="--minimized" in sys.argv).run()
    except SystemExit:
        raise
    except ImportError as error:
        log.exception("Missing package")
        alert(f"Candy is missing a package:\n{error}\n\nRun:  pip install -r requirements-app.txt")
    except Exception as error:
        log.exception("Candy crashed")
        alert(f"Candy could not start:\n{error}\n\nDetails are in candy.log")


if __name__ == "__main__":
    main()
