"""Candy desktop app.

    python app.py            normal start (window visible)
    python app.py --hidden   start in the tray; the window appears when you say the wake phrase
    pythonw app.py --hidden  same, with no console window at all (this is what auto-start uses)

Layout of the threads
    main thread    -> the native window (pywebview)
    worker thread  -> Candy's agent (loads the model, answers requests one at a time)
    listener       -> always-on microphone, wake phrase, speech-to-text
    ui server      -> serves ui/ and talks to the orb over a WebSocket
"""
import os
import queue
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)                      # so .env, candy.log etc. work when started from Windows Startup
sys.path.insert(0, str(ROOT))

# pythonw has no console: send anything printed to the log file instead of crashing
if sys.stdout is None or sys.stderr is None:
    _log = open(ROOT / "candy.log", "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stdout or _log
    sys.stderr = sys.stderr or _log

import logging

import main as candy_main           # reuses create_candy() and the logging setup
from core.ui_bridge import UIBridge

log = logging.getLogger("candy.app")

HIDE_WINDOW_WHEN_ASLEEP = True      # window disappears into the tray when the conversation ends


class CandyApp:
    def __init__(self, hidden=False):
        self.hidden = hidden
        self.inbox = queue.Queue()          # requests for the agent (from voice or the UI)
        self.confirm = queue.Queue()        # yes/no answers from the confirmation buttons
        self.window = None
        self.tray = None
        self.listener = None
        self._quitting = False
        self.ui = UIBridge(on_message=self._on_ui_message)

    # ---- messages coming from the orb window -----------------------------
    def _on_ui_message(self, data: dict):
        kind = data.get("type")
        if kind == "user_message" and data.get("text"):
            self.inbox.put(str(data["text"]))
        elif kind == "confirm_reply":
            self.confirm.put(bool(data.get("approved")))

    # ---- window helpers ---------------------------------------------------
    def show(self):
        if self.window:
            try:
                self.window.show()
                self.window.restore()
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
        # With a tray icon the X button just hides Candy; without one it quits (otherwise it could not come back)
        if self._quitting or not self.tray:
            return True
        self.hide()
        return False

    # ---- voice callbacks ---------------------------------------------------
    def _on_wake(self):
        self.show()
        self.ui.send({"type": "state", "value": "listening"})

    def _on_utterance(self, text: str):
        self.inbox.put(text)

    def _on_sleep(self):
        self.ui.send({"type": "state", "value": "idle"})
        if HIDE_WINDOW_WHEN_ASLEEP:
            self.hide()

    def _on_level(self, value: float):
        self.ui.send({"type": "level", "value": round(value, 3)})

    def _resting_state(self):
        awake = bool(self.listener and self.listener.awake)
        self.ui.send({"type": "state", "value": "listening" if awake else "idle"})

    # ---- the agent worker --------------------------------------------------
    def _worker(self):
        try:
            agent, _windows = candy_main.create_candy(on_event=self.ui.send)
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
            self.listener.muted = True                    # do not hear Candy's own voice while busy
        self.ui.send({"type": "user_text", "text": text})
        self.ui.send({"type": "state", "value": "thinking"})
        try:
            result = agent.ask(text)

            if result.get("status") == "confirmation_required":
                self.show()
                self.ui.send({"type": "confirm", "prompt": result.get("prompt") or result.get("response", "")})
                try:
                    approved = self.confirm.get(timeout=120)
                except queue.Empty:
                    approved = False                      # no answer = do not do it
                self.ui.send({"type": "state", "value": "thinking"})
                result = agent.approve_pending() if approved else agent.reject_pending()

            self.ui.send({"type": "reply", "text": result.get("response", "")})
        except Exception as error:
            log.exception("Request failed")
            self.ui.send({"type": "reply", "text": f"Candy error: {error}"})
        finally:
            if self.listener:
                self.listener.touch()
                self.listener.muted = False
            self._resting_state()

    # ---- optional pieces ---------------------------------------------------
    def _start_listener(self):
        try:
            from core.listener import HandsFreeListener
        except Exception:
            log.exception("Listener module unavailable")
            return
        self.listener = HandsFreeListener(
            on_wake=self._on_wake,
            on_utterance=self._on_utterance,
            on_sleep=self._on_sleep,
            on_level=self._on_level,
        )
        self.listener.start()

    def _start_tray(self):
        try:
            import pystray
            from PIL import Image, ImageDraw
        except ImportError:
            log.warning("pystray/pillow not installed: no tray icon (pip install pystray pillow)")
            return
        image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        ImageDraw.Draw(image).ellipse((6, 6, 58, 58), fill=(150, 110, 255, 255))
        menu = pystray.Menu(
            pystray.MenuItem("Show Candy", lambda *_: self.show(), default=True),
            pystray.MenuItem("Quit", lambda *_: self.quit()),
        )
        self.tray = pystray.Icon("Candy", image, "Candy", menu)
        self.tray.run_detached()

    # ---- run ---------------------------------------------------------------
    def run(self):
        try:
            import webview
        except ImportError:
            print("Missing package. Run: pip install -r requirements-app.txt")
            sys.exit(1)

        # If another Candy is already running the port is taken: start() fails and we stop here.
        if not self.ui.start(open_browser=False):
            sys.exit(1)

        threading.Thread(target=self._worker, name="candy-worker", daemon=True).start()
        self._start_listener()
        self._start_tray()

        self.window = webview.create_window(
            "Candy",
            f"http://{self.ui.host}:{self.ui.port}/",
            width=460, height=640,
            background_color="#000000",
            hidden=self.hidden and self.tray is not None,   # never hide with no tray icon to bring it back
        )
        self.window.events.closing += self._on_closing
        webview.start()                   # blocks until the window is destroyed
        self._quitting = True


if __name__ == "__main__":
    CandyApp(hidden="--hidden" in sys.argv).run()