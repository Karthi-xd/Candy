import importlib.util
import logging
import subprocess
import sys

# Tracebacks go to a log file, not the chat window. Errors are still handed to Candy and reported plainly.
logging.basicConfig(
    filename="candy.log", level=logging.WARNING, encoding="utf-8",
    format="%(asctime)s %(name)s %(levelname)s %(message)s",
)

# import name -> (pip package, what it enables). Required ones stop Candy from starting.
_REQUIRED = {
    "psutil": ("psutil", "system and process tools"),
    "openai": ("openai", "Gemini connection"),
    "ollama": ("ollama", "offline model"),
    "dotenv": ("python-dotenv", ".env settings"),
    "aiohttp": ("aiohttp", "orb UI server"),          # NEW
}

_OPTIONAL = {
    "win32gui": ("pywin32", "clipboard, services (windows work without it)"),
    "comtypes": ("comtypes", "exact volume control"),
    "pycaw": ("pycaw", "exact volume control"),
    "winotify": ("winotify", "toast notifications"),
    "PIL": ("pillow", "screenshots"),
}


def check_dependencies():
    """Offer to install anything missing, so tools do not fail halfway through a request."""
    def missing(group):
        return {pip: why for mod, (pip, why) in group.items() if importlib.util.find_spec(mod) is None}

    need, nice = missing(_REQUIRED), missing(_OPTIONAL)
    if not (need or nice):
        return

    packages = sorted({*need, *nice})
    print("\nSome packages Candy uses are not installed in this Python:")
    for pip, why in {**need, **nice}.items():
        print(f"  - {pip}: {why}")
    try:
        answer = input(f"Install them now with pip? (y/n): ").strip().lower()
    except EOFError:
        answer = "n"

    if answer in {"y", "yes"}:
        code = subprocess.call([sys.executable, "-m", "pip", "install", *packages])
        print("Installed.\n" if code == 0 else "pip reported a problem; Candy will use fallbacks where it can.\n")
    elif need:
        print(f"Required packages missing; run: {sys.executable} -m pip install {' '.join(need)}")
        sys.exit(1)
    else:
        print("Skipping. Candy will use built-in fallbacks (for example the volume keys).\n")


class LivePrinter:
    """Prints the reply word by word as it arrives (much faster-feeling with Ollama)."""

    def __init__(self):
        self.active = False

    def __call__(self, event: dict):
        if event.get("type") == "assistant_delta":
            if not self.active:
                print("\nCandy: ", end="", flush=True)
                self.active = True
            print(event.get("content", ""), end="", flush=True)

    def finish(self) -> bool:
        """End the live line. Returns True if something was printed live."""
        was_active = self.active
        if was_active:
            print("\n")
        self.active = False
        return was_active


def create_candy(on_event=None):
    from core.llm import CandyLLM
    from core.agents import CandyAgent
    from tools.registry import ToolRegistry
    from tools.windows import WindowsCapabilityLayer

    registry = ToolRegistry(coerce=True)  # "5" -> 5, "true" -> True: forgive sloppy model output
    windows = WindowsCapabilityLayer(registry)

    # Models come from .env (GEMINI_MODEL / GEMINI_FALLBACK_MODELS / OLLAMA_MODEL).
    # Do NOT pass an Ollama model name here: it would be sent to Gemini.
    llm = CandyLLM()
    llm.warm_up()  # load the local model in the background so offline replies start fast

    agent = CandyAgent(
        llm=llm,
        registry=registry,
        on_event=on_event,
        stream=True,
        context_provider=windows.screen_summary,
        chat_kwargs={
            "keep_alive": "30m",
            "options": {
                "num_ctx": 8192,
                "temperature": 0.2,
            },
        },
    )
    return agent, windows


def run_candy():
    check_dependencies()

    # NEW: the UI comes up first, before the (slow) model/agent setup.
    from core.ui_bridge import UIBridge
    ui = UIBridge()
    ui.start()                                   # serves ui/ and opens the browser
    ui.send({"type": "state", "value": "idle"})

    printer = LivePrinter()

    def on_event(event: dict):
        printer(event)                           # terminal (unchanged)
        ui.send(event)                           # NEW: orb gets every Candy event too

    agent, windows = create_candy(on_event=on_event)

    print("\nCandy is online. Type 'exit' to quit.")
    print(f"{len(agent.registry.get_available_tools())} tools loaded.\n")

    while True:
        try:
            user_input = input("You: ").strip()
            if user_input.lower() in {"exit", "quit"}:
                print("Candy: Shutting down.")
                break
            if not user_input:
                continue

            ui.send({"type": "state", "value": "thinking"})   # NEW
            result = agent.ask(user_input)
            streamed = printer.finish()

            if result["status"] == "confirmation_required":
                ui.send({"type": "state", "value": "idle"})   # NEW: waiting on you
                print(f"\nCandy: {result.get('prompt') or result['response']}")
                approval = input("(y/n): ").strip().lower()
                ui.send({"type": "state", "value": "thinking"})   # NEW
                if approval in {"y", "yes", "ok", "okay", "sure", "approve", "go", "yep", "yeah"}:
                    result = agent.approve_pending()
                else:
                    result = agent.reject_pending()
                streamed = printer.finish()

            ui.send({"type": "state", "value": "idle"})       # NEW

            # A completed reply was already printed live; show everything else (errors etc.).
            if not (streamed and result.get("status") == "completed"):
                print(f"\nCandy: {result.get('response', result)}\n")

        except KeyboardInterrupt:
            printer.finish()
            print("\nCandy: Shutting down.")
            break
        except Exception as error:
            printer.finish()
            ui.send({"type": "state", "value": "idle"})       # NEW
            print(f"\nCandy error: {error}")


if __name__ == "__main__":
    run_candy()