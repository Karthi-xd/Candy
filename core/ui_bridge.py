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
import threading
import webbrowser
from pathlib import Path

from aiohttp import web, WSMsgType

log = logging.getLogger(__name__)

UI_DIR = Path(__file__).resolve().parent.parent / "ui"


class UIBridge:
    def __init__(self, host="127.0.0.1", port=8765, on_user_message=None, on_message=None):
        self.host = host
        self.port = port
        self.on_user_message = on_user_message   # optional: called with text typed in the UI
        self.on_message = on_message             # optional: called with every dict the UI sends
        self._state = None                       # last orb state, replayed to new clients
        self.available = False
        self._loop = None
        self._clients = set()
        self._ready = threading.Event()

    # ---- public API ------------------------------------------------------
    def start(self, open_browser=True):
        """Start the server in a background thread. Returns True if the UI is up."""
        if not (UI_DIR / "index.html").exists():
            print(f"UI folder not found at {UI_DIR}. Candy will run without the orb.")
            return False

        threading.Thread(target=self._run, daemon=True).start()
        self._ready.wait(timeout=10)

        if not self.available:
            print(f"Could not start the UI on port {self.port} (already in use?). Candy will run without the orb.")
            return False

        url = f"http://{self.host}:{self.port}"
        print(f"Candy UI: {url}")
        if open_browser:
            webbrowser.open(url)
        return True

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
            app = web.Application()
            app.router.add_get("/ws", self._ws)
            app.router.add_get("/", self._index)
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