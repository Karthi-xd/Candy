"""Bridge between Candy (Python) and the orb UI (JavaScript in the ui/ folder).

- Serves ui/ over HTTP so the browser gets a secure origin (microphone works on localhost).
- Keeps a WebSocket open at /ws so Candy can push events to the orb.

Usage:
    ui = UIBridge()
    ui.start()                                   # starts server + opens the browser
    ui.send({"type": "state", "value": "thinking"})
"""
import asyncio
import json
import logging
import sys
import threading
import urllib.request
import webbrowser
from pathlib import Path

from aiohttp import web, WSMsgType

log = logging.getLogger(__name__)

if getattr(sys, "frozen", False):                       # running as a packaged Candy.exe
    UI_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) / "ui"
else:
    UI_DIR = Path(__file__).resolve().parent.parent / "ui"


@web.middleware
async def _never_cache(request, handler):
    """Always serve the current UI files, never an old cached copy."""
    response = await handler(request)
    response.headers["Cache-Control"] = "no-store"
    return response


class UIBridge:
    def __init__(self, host="127.0.0.1", port=8765, on_user_message=None, on_message=None, on_show=None):
        self.host = host
        self.port = port
        self.on_user_message = on_user_message   # optional: called with text typed in the UI
        self.on_message = on_message             # optional: called with every dict the UI sends
        self.on_show = on_show                   # optional: another copy of Candy asked this one to come forward
        self._state = None                       # last orb state, replayed to new clients
        self.available = False
        self._loop = None
        self._clients = set()
        self._ready = threading.Event()

    # ---- public API ------------------------------------------------------
    def start(self, open_browser=True):
        """Start the server in a background thread. Returns True if the UI is up."""
        if not (UI_DIR / "index.html").exists():
            log.error("UI folder not found at %s", UI_DIR)
            return False

        threading.Thread(target=self._run, daemon=True).start()
        self._ready.wait(timeout=10)

        if not self.available:
            log.error("Could not start the UI server on port %s (already in use?)", self.port)
            return False

        if open_browser:
            webbrowser.open(f"http://{self.host}:{self.port}")
        return True

    def ask_existing_to_show(self):
        """Used by a second copy of Candy: wake the first one instead of starting again."""
        try:
            urllib.request.urlopen(f"http://{self.host}:{self.port}/show", timeout=2).read()
            return True
        except Exception:
            return False

    def send(self, event: dict):
        """Thread-safe. Safe to call even if the UI is not running."""
        if event.get("type") == "state":
            self._state = event.get("value")
        if not self.available or self._loop is None:
            return
        asyncio.run_coroutine_threadsafe(self._broadcast(event), self._loop)

    # ---- internals -------------------------------------------------------
    def _run(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            app = web.Application(middlewares=[_never_cache])
            app.router.add_get("/ws", self._ws)
            app.router.add_get("/", self._index)
            app.router.add_get("/show", self._show)
            app.router.add_static("/", UI_DIR)

            runner = web.AppRunner(app)
            self._loop.run_until_complete(runner.setup())
            self._loop.run_until_complete(web.TCPSite(runner, self.host, self.port).start())
            self.available = True
        except Exception as error:
            log.warning("UI server failed to start: %s", error)
            self._ready.set()
            return

        self._ready.set()
        self._loop.run_forever()

    async def _show(self, request):
        if self.on_show:
            self.on_show()
        return web.Response(text="ok")

    async def _index(self, request):
        return web.FileResponse(UI_DIR / "index.html")

    async def _ws(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self._clients.add(ws)
        if self._state:                          # a window opened later still shows the right state
            await ws.send_str(json.dumps({"type": "state", "value": self._state}))
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(msg.data)
                except ValueError:
                    continue
                if not isinstance(data, dict):
                    continue
                if self.on_message:
                    self.on_message(data)
                if self.on_user_message and data.get("type") == "user_message" and data.get("text"):
                    self.on_user_message(data["text"])
        finally:
            self._clients.discard(ws)
        return ws

    async def _broadcast(self, event: dict):
        data = json.dumps(event, default=str)
        for ws in list(self._clients):
            try:
                await ws.send_str(data)
            except Exception:
                self._clients.discard(ws)