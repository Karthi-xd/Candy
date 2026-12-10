"""Makes the existing CandyAgent better without editing it.

    boost.apply(agent)

  * registers the everyday tools (brightness, battery, weather, settings pages, theme, ...)
  * puts the exact date, time and battery into every request, so "what time is it" never needs a tool
  * teaches the agent to answer like a voice assistant: short, direct, and doing things itself
  * writes timing lines to candy.log ("[timing] ...") so you can see where the seconds go
"""
from __future__ import annotations

import logging
import time
from datetime import datetime

log = logging.getLogger("candy.timing")

VOICE_GUIDE = """

Voice mode (everything you say is spoken aloud):
- Answer in one or two short, natural sentences. No markdown, lists, emojis or code unless the user asks for them.
- The CURRENT STATUS block gives the exact local date, time and battery. Answer time, date and battery
  questions from it directly. Never tell the user to look at the taskbar, a clock or their settings.
- Do things yourself with tools instead of explaining how the user could do them. Never answer "you can ..."
  when one of your tools can do it.
- Handy tools: set_master_volume, media_control, set_brightness, open_settings (any Windows Settings page:
  Wi-Fi, Bluetooth, display, sound, battery, updates ...), set_theme (dark or light mode), get_weather,
  desktop_action (show desktop, snap or maximise windows, task view, virtual desktops, snipping tool),
  scroll, get_datetime, get_battery.
- Questions about general knowledge, maths, translation, advice, jokes or explanations: answer from your own
  knowledge without tools.
- When you cannot do something, say so in one sentence and offer the closest thing you can do.
"""


def _status() -> str:
    now = datetime.now().astimezone()
    line = f"CURRENT STATUS: {now:%A}, {now:%B} {now.day}, {now.year}, {now.strftime('%I:%M %p').lstrip('0')} ({now.tzname()})"
    try:
        import psutil

        battery = psutil.sensors_battery()
        if battery is not None:
            state = "charging" if battery.power_plugged else "on battery"
            line += f"; battery {round(battery.percent)}% ({state})"
    except Exception:
        pass
    return line


def apply(agent) -> list[str]:
    """Upgrade a CandyAgent in place. Returns the names of the tools that were added."""
    added: list[str] = []
    try:
        from tools.everyday import install

        added = install(agent.registry)
    except Exception:
        log.exception("Could not install the everyday tools")

    agent.system_prompt = agent.system_prompt + VOICE_GUIDE

    original_screen_block = agent._screen_block

    def screen_block_with_status() -> str:
        started = time.perf_counter()
        screen = original_screen_block()
        took = time.perf_counter() - started
        if took > 0.4:
            log.warning("[timing] reading the screen took %.1fs", took)
        return f"\n\n{_status()}" + screen

    agent._screen_block = screen_block_with_status

    original_chat = agent._chat

    def timed_chat(tools):
        started = time.perf_counter()
        try:
            return original_chat(tools)
        finally:
            log.warning("[timing] model round took %.1fs", time.perf_counter() - started)

    agent._chat = timed_chat

    registry = agent.registry
    original_execute = registry.execute_safe

    def timed_execute(name, arguments=None, confirmed=False):
        started = time.perf_counter()
        try:
            return original_execute(name, arguments, confirmed)
        finally:
            took = time.perf_counter() - started
            if took > 0.3:
                log.warning("[timing] tool %s took %.1fs", name, took)

    registry.execute_safe = timed_execute
    return added