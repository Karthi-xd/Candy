from core.llm import CandyLLM
from core.agents import CandyAgent
from tools.registry import ToolRegistry
from tools.windows import WindowsCapabilityLayer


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
    registry = ToolRegistry()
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
    printer = LivePrinter()
    agent, windows = create_candy(on_event=printer)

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

            result = agent.ask(user_input)
            streamed = printer.finish()

            if result["status"] == "confirmation_required":
                print(f"\nCandy: {result['response']}")
                print(f"Action: {result['tool']}")
                print(f"Arguments: {result['arguments']}")

                approval = input("Approve? (y/n): ").strip().lower()

                if approval in {"y", "yes", "ok", "okay", "sure", "approve", "go", "yep", "yeah"}:
                    result = agent.approve_pending()
                else:
                    result = agent.reject_pending()
                streamed = printer.finish()

            # A completed reply was already printed live; show everything else (errors etc.).
            if not (streamed and result.get("status") == "completed"):
                print(f"\nCandy: {result.get('response', result)}\n")

        except KeyboardInterrupt:
            printer.finish()
            print("\nCandy: Shutting down.")
            break
        except Exception as error:
            printer.finish()
            print(f"\nCandy error: {error}")


if __name__ == "__main__":
    run_candy()