"""Candy desktop app.

    Candy.exe  /  python app.py            window opens maximised, Candy listens straight away
    pythonw app.py --hidden                starts in the tray, window appears when you say the wake phrase

Threads
    main thread    the native window (pywebview)
    worker thread  Candy's agent (loads the model, answers one request at a time)
    listener       always-on microphone, wake phrase, speech-to-text
    voice          Candy's text-to-speech
    ui server      serves ui/ and talks to the orb over a WebSocket

Nothing is printed to a console. Everything goes to candy.log.
"""
import ctypes
import os
import queue
import sys
import threading
from pathlib import Path

FROZEN = getattr(sys, "frozen", False)                       # True inside a packaged Candy.exe
ROOT = Path(sys.executable).parent if FROZEN else Path(__file__).resolve().parent
RES = Path(getattr(sys, "_MEIPASS", ROOT)) if FROZEN else ROOT
ICON = RES / "candy.ico"

os.chdir(ROOT)                                               # .env, candy.log etc. are found even when started by Windows
sys.path.insert(0, str(ROOT))
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")

# No console noise: everything that would be printed goes to the log file
_logfile = open(ROOT / "candy.log", "a", encoding="utf-8", buffering=1)
sys.stdout = _logfile
sys.stderr = _logfile

import logging

log = logging.getLogger("candy.app")

HIDE_WINDOW_WHEN_ASLEEP = True       # only used for the tray / auto-start mode


def alert(message: str):
    """A normal Windows message box, for errors the user needs to see."""
    try:
        ctypes.windll.user32.MessageBoxW(None, message, "Candy", 0x10)
    except Exception:
        pass


class CandyApp:
    def __init__(self, hidden=False):
        import main as candy_main                            # reuses create_candy() and the log setup
        from core.speaker import Speaker
        from core.ui_bridge import UIBridge

        self.candy_main = candy_main
        self.hidden = hidden
        self.inbox = queue.Queue()                           # requests for the agent (voice or UI)
        self.confirm = queue.Queue()                         # yes/no from the confirmation card
        self.window = None
        self.tray = None
        self.listener = None
        self._quitting = False
        self._streamed = False
        self.speaker = Speaker(on_speaking=self._on_speaking)
        self.ui = UIBridge(on_message=self._on_ui_message, on_show=self.show)

    # ---- messages coming from the window ---------------------------------
    def _on_ui_message(self, data: dict):
        kind = data.get("type")
        if kind == "user_message" and data.get("text"):
            self.inbox.put(str(data["text"]))
        elif kind == "confirm_reply":
            self.confirm.put(bool(data.get("approved")))

    # ---- window helpers ----------------------------------------------------
    def show(self):
        if not self.window:
            return
        try:
            self.window.show()
            self.window.restore()
            self.window.on_top = True                        # pop to the front once, then behave normally
            self.window.on_top = False
        except Exception:
            log.exception("show failed")

    def hide(self):
        if self.window:
            try:
                self.window.hide()
            except Exception:
                log.exception("hide failed")

    def quit(self):
        self._quitting = True
        if self.listener:
            self.listener.stop()
        self.inbox.put(None)
        if self.tray:
            try:
                self.tray.stop()
            except Exception:
                pass
        if self.window:
            try:
                self.window.destroy()
                return
            except Exception:
                pass
        os._exit(0)

    def _on_closing(self):
        # With a tray icon the X button only hides Candy; without one it quits (otherwise she could not come back)
        if self._quitting or not self.tray:
            return True
        self.hide()
        return False

    def _on_started(self):
        """Runs once the window exists: give it Candy's own icon instead of Python's."""
        try:
            from ctypes import wintypes
            hwnd = int(self.window.native.Handle.ToInt64())
            user32 = ctypes.windll.user32
            user32.LoadImageW.restype = wintypes.HANDLE
            user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            for size, which in ((48, 1), (16, 0)):           # ICON_BIG, ICON_SMALL
                icon = user32.LoadImageW(None, str(ICON), 1, size, size, 0x10)
                if icon:
                    user32.SendMessageW(hwnd, 0x80, which, int(icon))   # WM_SETICON
        except Exception:
            log.exception("Could not set the window icon")

    # ---- voice / listening callbacks ----------------------------------------
    def _awake(self) -> bool:
        return bool(self.listener and self.listener.awake)

    def _on_wake(self):
        self.show()
        self.ui.send({"type": "state", "value": "listening"})

    def _on_sleep(self):
        self.ui.send({"type": "state", "value": "idle"})
        if HIDE_WINDOW_WHEN_ASLEEP and self.hidden:
            self.hide()

    def _on_level(self, value: float):
        self.ui.send({"type": "level", "value": round(value, 3)})

    def _on_speech_start(self):
        if self._awake():
            self.ui.send({"type": "hearing"})

    def _on_speech_end(self):
        if self._awake():
            self.ui.send({"type": "transcribing"})

    def _on_speech_abort(self):
        self._resting_state()

    def _on_speaking(self, speaking: bool):
        self.ui.send({"type": "speech", "speaking": speaking})
        if not speaking and self.listener:
            self.listener.touch()                            # the sleep timer starts after she stops talking

    def _resting_state(self):
        self.ui.send({"type": "state", "value": "listening" if self._awake() else "idle"})

    # ---- the agent worker ------------------------------------------------------
    def _on_event(self, event: dict):
        self.ui.send(event)                                  # the window gets every event
        if event.get("type") == "assistant_delta":           # and Candy speaks as the text streams in
            self._streamed = True
            self.speaker.feed(event.get("content", ""))

    def _worker(self):
        try:
            agent, _windows = self.candy_main.create_candy(on_event=self._on_event)
        except Exception as error:
            log.exception("Candy failed to start")
            self.ui.send({"type": "reply", "text": f"Candy could not start: {error}"})
            return

        self._resting_state()
        while True:
            text = self.inbox.get()
            if text is None:
                return
            self._handle(agent, text)

    def _handle(self, agent, text: str):
        if self.listener:
            self.listener.muted = True
        self._streamed = False
        self.ui.send({"type": "user_text", "text": text})
        self.ui.send({"type": "state", "value": "thinking"})
        try:
            result = agent.ask(text)

            if result.get("status") == "confirmation_required":
                prompt = result.get("prompt") or result.get("response", "")
                if self._streamed:
                    self.speaker.flush()
                else:
                    self.speaker.say(prompt)
                self.show()
                self.ui.send({"type": "confirm", "prompt": prompt})
                try:
                    approved = self.confirm.get(timeout=120)
                except queue.Empty:
                    approved = False                         # no answer means no
                self._streamed = False
                self.ui.send({"type": "state", "value": "thinking"})
                result = agent.approve_pending() if approved else agent.reject_pending()

            reply = result.get("response", "")
            if self._streamed:
                self.speaker.flush()
            else:
                self.speaker.say(reply)
            self.ui.send({"type": "reply", "text": reply})
        except Exception as error:
            log.exception("Request failed")
            self.ui.send({"type": "reply", "text": f"Something went wrong: {error}"})
        finally:
            if self.listener:
                self.listener.touch()
                self.listener.muted = False                  # her own voice is still blocked by mute_check
            self._resting_state()

    # ---- optional pieces -----------------------------------------------------------
    def _start_listener(self):
        try:
            from core.listener import HandsFreeListener
        except Exception:
            log.exception("Listener module unavailable")
            return
        self.listener = HandsFreeListener(
            on_wake=self._on_wake,
            on_utterance=self.inbox.put,
            on_sleep=self._on_sleep,
            on_level=self._on_level,
            on_speech_start=self._on_speech_start,
            on_speech_end=self._on_speech_end,
            on_speech_abort=self._on_speech_abort,
            mute_check=lambda: self.speaker.busy,
            start_awake=not self.hidden,                     # opened by hand: listen right away
        )
        self.listener.start()

    def _start_tray(self):
        try:
            import pystray
            from PIL import Image
        except ImportError:
            log.warning("pystray/pillow not installed: no tray icon")
            return
        try:
            image = Image.open(ICON)
        except Exception:
            image = Image.new("RGBA", (64, 64), (150, 110, 255, 255))
        menu = pystray.Menu(
            pystray.MenuItem("Open Candy", lambda *_: self.show(), default=True),
            pystray.MenuItem("Quit", lambda *_: self.quit()),
        )
        self.tray = pystray.Icon("Candy", image, "Candy", menu)
        self.tray.run_detached()

    # ---- run ---------------------------------------------------------------------------
    def run(self):
        import webview

        # A second copy of Candy just brings the first one forward and exits
        if not self.ui.start(open_browser=False):
            self.ui.ask_existing_to_show()
            sys.exit(0)

        threading.Thread(target=self._worker, name="candy-worker", daemon=True).start()
        self._start_listener()
        self._start_tray()

        self.window = webview.create_window(
            "Candy",
            f"http://{self.ui.host}:{self.ui.port}/",
            maximized=True,
            min_size=(900, 600),
            background_color="#000000",
            hidden=self.hidden and self.tray is not None,    # never hide with no tray icon to bring her back
        )
        self.window.events.closing += self._on_closing
        webview.start(self._on_started)                      # blocks until the window is destroyed
        self._quitting = True


def main():
    try:
        # One taskbar identity for Candy, so Windows shows her icon and not Python's
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Candy.Assistant")
    except Exception:
        pass

    try:
        CandyApp(hidden="--hidden" in sys.argv).run()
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