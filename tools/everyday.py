"""Everyday tools Candy was missing.

    get_datetime     the time, date and weekday
    get_battery      battery level and charging state
    get_brightness / set_brightness    screen brightness (laptop screens)
    open_settings    any Windows Settings page (Wi-Fi, Bluetooth, display, sound ...)
    set_theme        dark / light mode
    get_weather      weather for a city, or where you are
    desktop_action   show desktop, snap windows, task view, virtual desktops, snipping tool ...
    scroll           scroll the window under the mouse

Install:   from tools.everyday import install; install(registry)
None of these need approval: they are harmless and reversible.
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import subprocess
import time
import urllib.parse
import urllib.request
from datetime import datetime

log = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def _powershell(script: str, timeout: float = 12.0):
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)             # no flashing console window
    done = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
        capture_output=True, text=True, timeout=timeout, creationflags=flags,
    )
    return done.returncode, (done.stdout or "").strip(), (done.stderr or "").strip()


def _get_json(url: str, timeout: float = 6.0) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": "Candy/1.0"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


_VK = {"WIN": 0x5B, "CTRL": 0x11, "ALT": 0x12, "SHIFT": 0x10, "TAB": 0x09,
       "D": 0x44, "M": 0x4D, "S": 0x53, "N": 0x4E, "A": 0x41,
       "LEFT": 0x25, "UP": 0x26, "RIGHT": 0x27, "DOWN": 0x28}


def _hotkey(*names: str):
    keys = [_VK[n] for n in names]
    user32 = ctypes.windll.user32
    for vk in keys:
        user32.keybd_event(vk, 0, 0, 0)
        time.sleep(0.015)
    for vk in reversed(keys):
        user32.keybd_event(vk, 0, 2, 0)                              # KEYEVENTF_KEYUP
        time.sleep(0.015)


# --------------------------------------------------------------------------- #
# tools
# --------------------------------------------------------------------------- #


def get_datetime() -> dict:
    """Current local time, date and weekday."""
    now = datetime.now().astimezone()
    return {
        "success": True,
        "time": now.strftime("%I:%M %p").lstrip("0"),
        "date": f"{now:%A}, {now:%B} {now.day}, {now.year}",
        "weekday": now.strftime("%A"),
        "timezone": now.tzname(),
    }


def get_battery() -> dict:
    """Battery percentage, whether it is charging, and the time left."""
    import psutil

    battery = psutil.sensors_battery()
    if battery is None:
        return {"success": True, "has_battery": False, "note": "This PC has no battery."}
    left = battery.secsleft
    unknown = left in (psutil.POWER_TIME_UNLIMITED, psutil.POWER_TIME_UNKNOWN) or left < 0
    return {
        "success": True,
        "has_battery": True,
        "percent": round(battery.percent),
        "plugged_in": bool(battery.power_plugged),
        "minutes_left": None if unknown else int(left // 60),
    }


_NO_BRIGHTNESS = (
    "I can't change this screen's brightness. Windows only allows it for laptop screens; "
    "external monitors have to be adjusted with their own buttons."
)


def get_brightness() -> dict:
    """Current screen brightness (laptop screens)."""
    code, out, _err = _powershell(
        "(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness | Select-Object -First 1).CurrentBrightness")
    if code != 0 or not out.strip().isdigit():
        raise RuntimeError(_NO_BRIGHTNESS)
    return {"success": True, "brightness": int(out.strip())}


def set_brightness(level: int | None = None, change: int | None = None) -> dict:
    """Set the brightness to a level (0-100), or change it by a number of points (negative = dimmer)."""
    if level is None and change is None:
        return get_brightness()
    expr = str(int(level)) if level is not None else f"($cur + ({int(change)}))"
    script = (
        "$cur = (Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness | Select-Object -First 1).CurrentBrightness;"
        "if ($null -eq $cur) { exit 3 };"
        f"$t = [Math]::Max(0, [Math]::Min(100, {expr}));"
        "Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods | "
        "Invoke-CimMethod -MethodName WmiSetBrightness -Arguments @{Timeout=[uint32]1; Brightness=[byte]$t} | Out-Null;"
        "Write-Output $t"
    )
    code, out, _err = _powershell(script)
    if code != 0 or not out.strip().lstrip("-").isdigit():
        raise RuntimeError(_NO_BRIGHTNESS)
    return {"success": True, "brightness": int(out.strip())}


_SETTINGS = {
    "home": "ms-settings:", "wifi": "ms-settings:network-wifi", "network": "ms-settings:network",
    "bluetooth": "ms-settings:bluetooth", "airplane_mode": "ms-settings:network-airplanemode",
    "hotspot": "ms-settings:network-mobilehotspot", "vpn": "ms-settings:network-vpn",
    "display": "ms-settings:display", "night_light": "ms-settings:nightlight",
    "sound": "ms-settings:sound", "notifications": "ms-settings:notifications",
    "focus": "ms-settings:quiethours", "battery": "ms-settings:batterysaver",
    "power": "ms-settings:powersleep", "storage": "ms-settings:storagesense",
    "apps": "ms-settings:appsfeatures", "default_apps": "ms-settings:defaultapps",
    "startup_apps": "ms-settings:startupapps", "windows_update": "ms-settings:windowsupdate",
    "privacy": "ms-settings:privacy", "microphone": "ms-settings:privacy-microphone",
    "camera": "ms-settings:privacy-webcam", "personalization": "ms-settings:personalization",
    "background": "ms-settings:personalization-background", "colors": "ms-settings:colors",
    "printers": "ms-settings:printers", "mouse": "ms-settings:mousetouchpad",
    "keyboard": "ms-settings:typing", "accessibility": "ms-settings:easeofaccess",
    "date_time": "ms-settings:dateandtime", "language": "ms-settings:regionlanguage",
    "about": "ms-settings:about",
}


def open_settings(page: str = "home") -> dict:
    """Open a Windows Settings page."""
    uri = _SETTINGS.get(page)
    if uri is None:
        raise ValueError(f"Unknown settings page '{page}'. Options: {', '.join(sorted(_SETTINGS))}")
    os.startfile(uri)                                                  # noqa: S606 - fixed ms-settings: links only
    return {"success": True, "opened": page}


def set_theme(mode: str = "toggle") -> dict:
    """Switch Windows between dark and light mode."""
    import winreg

    path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        is_light = bool(winreg.QueryValueEx(key, "AppsUseLightTheme")[0])
        want_light = (mode == "light") if mode in ("light", "dark") else not is_light
        for name in ("AppsUseLightTheme", "SystemUsesLightTheme"):
            winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, int(want_light))
    try:                                                               # tell running apps to repaint
        send = ctypes.windll.user32.SendMessageTimeoutW
        send.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p]
        text = ctypes.create_unicode_buffer("ImmersiveColorSet")
        send(0xFFFF, 0x001A, None, ctypes.cast(text, ctypes.c_void_p), 2, 2000, None)
    except Exception:
        log.debug("theme broadcast failed", exc_info=True)
    return {"success": True, "theme": "light" if want_light else "dark"}


_WEATHER_CODES = {
    0: "clear sky", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "foggy", 48: "foggy",
    51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 61: "light rain", 63: "rain", 65: "heavy rain",
    66: "freezing rain", 67: "freezing rain", 71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
    80: "light showers", 81: "showers", 82: "heavy showers", 85: "snow showers", 86: "snow showers",
    95: "thunderstorm", 96: "thunderstorm with hail", 99: "thunderstorm with hail",
}


def get_weather(city: str = "") -> dict:
    """Current weather and today's high, low and rain chance, for a city or for where the user is."""
    try:
        if city.strip():
            geo = _get_json("https://geocoding-api.open-meteo.com/v1/search?count=1&language=en&name="
                            + urllib.parse.quote(city.strip()))
            found = (geo.get("results") or [None])[0]
            if not found:
                raise RuntimeError(f"I couldn't find a place called {city.strip()}.")
            lat, lon, place = found["latitude"], found["longitude"], found.get("name", city)
        else:
            here = _get_json("https://ipwho.is/")
            lat, lon, place = here["latitude"], here["longitude"], here.get("city") or "your area"

        data = _get_json(
            "https://api.open-meteo.com/v1/forecast?"
            f"latitude={lat}&longitude={lon}&timezone=auto&forecast_days=1"
            "&current=temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m"
            "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max")
    except RuntimeError:
        raise
    except Exception as error:
        raise RuntimeError(f"I couldn't reach the weather service ({error}).") from None

    now, day = data["current"], data["daily"]
    return {
        "success": True,
        "place": place,
        "conditions": _WEATHER_CODES.get(now.get("weather_code"), "unknown"),
        "temperature_c": round(now["temperature_2m"]),
        "feels_like_c": round(now["apparent_temperature"]),
        "humidity_percent": now["relative_humidity_2m"],
        "wind_kmh": round(now["wind_speed_10m"]),
        "high_c": round(day["temperature_2m_max"][0]),
        "low_c": round(day["temperature_2m_min"][0]),
        "rain_chance_percent": day["precipitation_probability_max"][0],
    }


_DESKTOP = {
    "show_desktop": ("WIN", "D"), "minimize_all": ("WIN", "M"), "restore_all": ("WIN", "SHIFT", "M"),
    "snap_left": ("WIN", "LEFT"), "snap_right": ("WIN", "RIGHT"),
    "maximize_window": ("WIN", "UP"), "minimize_window": ("WIN", "DOWN"),
    "task_view": ("WIN", "TAB"), "switch_window": ("ALT", "TAB"),
    "next_desktop": ("CTRL", "WIN", "RIGHT"), "previous_desktop": ("CTRL", "WIN", "LEFT"),
    "new_desktop": ("CTRL", "WIN", "D"), "windows_search": ("WIN", "S"),
    "notifications": ("WIN", "N"), "quick_settings": ("WIN", "A"),
    "snipping_tool": ("WIN", "SHIFT", "S"),
}


def desktop_action(action: str) -> dict:
    """Common desktop shortcuts: show the desktop, snap or maximise the current window, switch windows or virtual desktops."""
    keys = _DESKTOP.get(action)
    if keys is None:
        raise ValueError(f"Unknown action '{action}'. Options: {', '.join(sorted(_DESKTOP))}")
    _hotkey(*keys)
    return {"success": True, "action": action}


def scroll(direction: str = "down", amount: int = 5) -> dict:
    """Scroll the window under the mouse up or down by a number of notches."""
    notches = max(1, min(30, int(amount)))
    delta = 120 * notches * (1 if direction == "up" else -1)
    ctypes.windll.user32.mouse_event(0x0800, 0, 0, delta, 0)       # MOUSEEVENTF_WHEEL (negative = down)
    return {"success": True, "direction": direction, "notches": notches}


# --------------------------------------------------------------------------- #
# registration
# --------------------------------------------------------------------------- #


def _schema(properties: dict, required=()) -> dict:
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


def install(registry) -> list[str]:
    """Register every tool above. Returns the names that were added."""
    specs = [
        ("get_datetime", "Get the current local time, date and weekday. Use this for any 'what time / what day / what date' question.",
         _schema({}), get_datetime),
        ("get_battery", "Get the battery percentage, whether it is charging, and the time left.",
         _schema({}), get_battery),
        ("get_brightness", "Get the current screen brightness (laptop screens).",
         _schema({}), get_brightness),
        ("set_brightness", "Set the screen brightness to a level 0-100, or change it by a number of points "
                           "(use a negative change to dim). Laptop screens only.",
         _schema({"level": {"type": "integer", "minimum": 0, "maximum": 100},
                  "change": {"type": "integer", "minimum": -100, "maximum": 100}}), set_brightness),
        ("open_settings", "Open a Windows Settings page: Wi-Fi, Bluetooth, display, sound, battery, apps, updates, privacy, etc.",
         _schema({"page": {"type": "string", "enum": sorted(_SETTINGS)}}, ("page",)), open_settings),
        ("set_theme", "Switch Windows between dark mode and light mode, or toggle it.",
         _schema({"mode": {"type": "string", "enum": ["dark", "light", "toggle"]}}), set_theme),
        ("get_weather", "Get the current weather and today's forecast for a city. Leave the city empty for the user's own location.",
         _schema({"city": {"type": "string", "maxLength": 80}}), get_weather),
        ("desktop_action", "Desktop shortcuts: show the desktop, minimise all, snap the current window left or right, "
                           "maximise or minimise it, task view, switch window, next or previous virtual desktop, "
                           "new desktop, Windows search, notifications, quick settings, snipping tool.",
         _schema({"action": {"type": "string", "enum": sorted(_DESKTOP)}}, ("action",)), desktop_action),
        ("scroll", "Scroll the page or window under the mouse up or down.",
         _schema({"direction": {"type": "string", "enum": ["up", "down"]},
                  "amount": {"type": "integer", "minimum": 1, "maximum": 30}}), scroll),
    ]
    added = []
    for name, description, parameters, function in specs:
        if name in registry:                                           # never clash with an existing tool
            continue
        registry.register(name=name, description=description, parameters=parameters,
                          function=function, requires_confirmation=False)
        added.append(name)
    return added