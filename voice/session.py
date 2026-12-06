"""One conversation turn:
hear -> voice lock -> transcribe -> wake word / local command -> agent (speaking as it writes) -> approve."""
import logging
import time

from . import config
from .intents import match_local, strip_wake_word
from .keys import key_pressed
from .streaming import SpeechStreamer

logger = logging.getLogger(__name__)

HELP = """Commands:  /voice  choose Candy's voice      /speed 1.2   speaking speed (0.6-1.6)
           /mute /unmute  silence or restore spoken replies      /enroll  re-teach your voice
Say:       "talk slower", "switch your voice to Emma", "Candy, ..." (hands-free)
Any key stops Candy mid-sentence."""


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
    def __init__(self, agent, mic, gate, stt, tts, printer, speech: SpeechStreamer, *,
                 approve=typed_approval, hands_free=False, debug=False,
                 wake_word=config.WAKE_WORD, follow_up=config.FOLLOW_UP_SECONDS):
        self.agent, self.mic, self.gate = agent, mic, gate
        self.stt, self.tts, self.printer, self.speech = stt, tts, printer, speech
        self.approve, self.hands_free, self.debug = approve, hands_free, debug
        self.wake_word, self.follow_up = wake_word, follow_up
        self._last_active = float("-inf")
        self._streamed = False
        self._rejections = 0

    # -- helpers ------------------------------------------------------------- #

    def _in_conversation(self) -> bool:
        return time.monotonic() - self._last_active < self.follow_up

    def _note(self, message: str) -> None:
        """Something worth telling a person using push-to-talk. Hands-free stays quiet."""
        if not self.hands_free:
            print(message)

    def _debug(self, message: str) -> None:
        if self.debug:
            print(f"[voice] {message}")

    def _wait_for_speech(self) -> None:
        """Wait for Candy to finish talking. Any key cuts her off."""
        while not self.tts.wait(0.05):
            if key_pressed():
                self.tts.stop()
                break

    # -- listening ------------------------------------------------------------ #

    def voice_turn(self, timeout: float | None = 8) -> None:
        if not self.hands_free:
            self.tts.chime()
            print("Listening...")
        else:
            print("Listening...", end="\r", flush=True)
        audio = self.mic.listen(timeout=timeout)
        if audio is None:
            return
        heard_at = time.perf_counter()
        seconds = len(audio) / config.SAMPLE_RATE

        verdict = self.gate.check(audio, in_conversation=self._in_conversation())
        self._debug(f"{verdict.status}: {verdict.reason or verdict.score:}")
        if verdict.status in {"rejected", "too_short"}:
            self._turned_away(verdict.status)
            return
        self._rejections = 0

        text = self.stt.transcribe(audio)  # only audio that passed the voice lock is ever transcribed
        self._debug(f"transcribed in {time.perf_counter() - heard_at:.1f}s: {text!r}")
        if not text:
            return
        addressed, cleaned = strip_wake_word(text, self.wake_word)
        if verdict.status == "borderline" and not addressed:
            self._note(f"I wasn't sure that was you. Say \"{self.wake_word.title()}, ...\" or try again.")
            return
        if self.hands_free and not addressed and not self._in_conversation():
            self._debug("not addressed to Candy; ignored")
            return

        self.gate.learn(verdict, seconds)
        print(f"You: {cleaned or text}")
        if not cleaned:  # they only said her name
            self._reply_locally("Yes?")
            return
        self.handle_text(cleaned)

    def _turned_away(self, status: str) -> None:
        if status == "too_short":
            self._note("That was too short to verify. Say a full sentence.")
            return
        self._rejections += 1
        self._note("That didn't sound like you, so I ignored it.")
        if self._rejections == 3 and not self.hands_free:
            self._note("Having trouble? Type /enroll to teach Candy your voice again (about 20 seconds).")

    # -- handling what was said ------------------------------------------------ #

    def handle_text(self, text: str) -> None:
        local = match_local(text)
        if local:
            self._run_local(*local)
        else:
            self.text_turn(text)

    def _reply_locally(self, message: str) -> None:
        print(f"\nCandy: {message}")
        self.tts.say(message)
        self._wait_for_speech()
        self._last_active = time.monotonic()

    def _run_local(self, command: str, argument: str | None) -> None:
        from .voices import describe, find_voice  # imported here: the picker pulls in download code

        if command == "dismiss":
            return self._reply_locally("Okay.")
        if command == "thanks":
            return self._reply_locally("Anytime.")
        if command in {"faster", "slower"}:
            speed = self.tts.set_speed(self.tts.settings.speed + (0.15 if command == "faster" else -0.15))
            return self._reply_locally(f"Okay, speaking at {speed:.1f} times speed. How's this?")
        voice = find_voice(argument or "")
        if voice is None:
            return self._reply_locally(f"I don't have a voice called {argument}. Type /voice to see them.")
        try:
            self.tts.set_voice(voice, save=True)
        except Exception as error:
            return self._reply_locally(f"I couldn't switch to that voice: {error}")
        print(f"(Voice is now {describe(voice)})")
        self._reply_locally("Hi, this is my new voice.")

    def text_turn(self, text: str) -> None:
        asked = time.perf_counter()
        self.tts.first_audio_at = None
        try:
            result = self._call(self.agent.ask, text)
            while result["status"] == "confirmation_required":
                prompt = result.get("prompt") or result["response"]
                print(f"\nCandy: {prompt}")
                self.tts.say(prompt)
                self._wait_for_speech()
                result = self._call(self.agent.approve_pending if self.approve(prompt) else self.agent.reject_pending)
            if not (self._streamed and result["status"] == "completed"):
                print(f"\nCandy: {result['response']}")
            if not self.speech.final_spoken:  # errors, rejections, pending approvals are never streamed
                self.tts.say(result["response"])
            self._wait_for_speech()
        except BaseException:
            self.tts.stop()
            raise
        self._last_active = time.monotonic()
        if self.tts.first_audio_at:
            self._debug(f"first word spoken {self.tts.first_audio_at - asked:.1f}s after the request")

    def _call(self, function, *args) -> dict:
        self.speech.begin_call()
        result = function(*args)
        self.speech.flush()
        self._streamed = self.printer.finish()
        return result

    # -- typed commands (push-to-talk mode) ------------------------------------- #

    def command(self, line: str) -> None:
        name, _, argument = line.strip().partition(" ")
        name = name.lower()
        settings = self.tts.settings
        if name == "/voice":
            from .voices import pick

            pick(self.tts)
        elif name == "/speed":
            try:
                print(f"Speed is now {self.tts.set_speed(float(argument)):.2f}x.")
            except ValueError:
                print(f"Speed is {settings.speed:.2f}x. Use /speed 1.2 (0.6 = slow, 1.6 = fast).")
        elif name in {"/mute", "/unmute"}:
            settings.speak_replies = name == "/unmute"
            settings.save()
            print("Spoken replies are on." if settings.speak_replies else "Spoken replies are off (text only).")
        elif name == "/enroll":
            from . import enroll

            if enroll.run(self.mic, self.gate.embedder, add=argument.strip() == "add"):
                self.gate.reload()
        else:
            print(HELP)