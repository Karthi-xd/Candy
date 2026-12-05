"""One conversation turn: hear -> verify speaker -> transcribe -> agent -> approve -> speak."""
import logging
import time

logger = logging.getLogger(__name__)


def typed_approval(prompt: str) -> bool:
    """Approval is keyboard only. Voice can never approve a risky action."""
    try:
        import msvcrt  # drop keys already buffered, including ones a tool may have typed

        while msvcrt.kbhit():
            msvcrt.getwch()
    except ImportError:
        pass
    return input("(y/n): ").strip().lower() in {"y", "yes"}


class VoiceSession:
    def __init__(self, agent, mic, gate, stt, tts, printer, approve=typed_approval):
        self.agent, self.mic, self.gate = agent, mic, gate
        self.stt, self.tts, self.printer = stt, tts, printer
        self.approve = approve

    def voice_turn(self, timeout: float | None = 8) -> None:
        print("Listening...")
        audio = self.mic.listen(timeout=timeout)
        if audio is None:
            return
        allowed, reason = self.gate.check(audio)
        if not allowed:  # rejected audio is never transcribed or sent anywhere
            print(f"Ignored: {reason}")
            return
        started = time.perf_counter()
        text = self.stt.transcribe(audio)
        if text:
            print(f"You: {text}   ({reason}; transcribed in {time.perf_counter() - started:.1f}s)")
            self.text_turn(text)

    def text_turn(self, text: str) -> None:
        result = self.agent.ask(text)
        streamed = self.printer.finish()
        while result["status"] == "confirmation_required":
            prompt = result.get("prompt") or result["response"]
            print(f"\nCandy: {prompt}")
            self._say(prompt)
            result = self.agent.approve_pending() if self.approve(prompt) else self.agent.reject_pending()
            streamed = self.printer.finish()
        if not (streamed and result["status"] == "completed"):
            print(f"\nCandy: {result['response']}")
        self._say(result["response"])

    def _say(self, text: str) -> None:
        try:
            self.tts.speak(text)
        except Exception:  # a broken speaker must not block an approval or kill the session
            logger.exception("speech output failed")
            print("(Could not speak that; see candy.log)")