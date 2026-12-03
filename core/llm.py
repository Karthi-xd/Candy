"""
core/llm.py

Hybrid LLM client for Candy.

    Internet reachable   -> Gemini (cloud)
    Internet unreachable -> Ollama (local)
    Internet is back     -> Gemini again, automatically (no restart needed)

What changed in this version (fixes for the constant 503 / 404 / crashes)
  * Gemini 3.x thought signatures. Gemini 3 models reject a tool-calling conversation unless
    the `thought_signature` they returned is sent back inside `extra_content.google`. The old
    code threw it away, so every turn that used a tool failed. It is now preserved, and when a
    tool call came from another model (e.g. Ollama) Google's documented placeholder
    `skip_thought_signature_validator` is used instead.
  * 503 / 429 / 5xx (model overloaded) are retried with a short backoff on the same model.
  * If a model keeps failing (503) or does not exist for your key (404), the next model in the
    chain is tried: GEMINI_MODEL -> GEMINI_FALLBACK_MODELS. A failing model is put on a
    cool-down, so the following requests do NOT waste time on it again.
  * If all Gemini models fail, that single request goes to Ollama. Gemini is tried again as
    soon as the cool-down ends (or the network is back) - no restart needed.
  * The real error ("HTTP 404: models/... is not found") is now printed, not hidden in a log.
  * Ollama is faster: replies are streamed token by token, only the tools that look relevant
    to the request are sent (51 tool schemas = ~4,300 tokens of prompt on EVERY round before),
    and the model can be pre-loaded in the background.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import random
import re
import socket
import threading
import time
import uuid
from collections.abc import Mapping

import ollama
import openai
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

logger = logging.getLogger(__name__)

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
GEMINI_HOST = "generativelanguage.googleapis.com"

# Used only if GEMINI_FALLBACK_MODELS is not set in .env
DEFAULT_GEMINI_FALLBACKS = "gemini-3.7-flash,gemini-2.5-flash"

# Google's documented placeholder for tool calls that were not produced by this Gemini model.
THOUGHT_SIGNATURE_BYPASS = "skip_thought_signature_validator"

# HTTP statuses that mean "try again in a moment".
_TRANSIENT_STATUS = {408, 429, 500, 502, 503, 504, 529}

# JSON-schema keys the Gemini OpenAI-compatible endpoint does not accept.
_GEMINI_BAD_SCHEMA_KEYS = {
    "additionalProperties",
    "$schema",
    "$comment",
    "$id",
    "examples",
    "default",
    "patternProperties",
    "uniqueItems",
    "multipleOf",
}


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


def _split_models(text: str | None) -> list[str]:
    return [m.strip() for m in (text or "").split(",") if m.strip()]


class GeminiUnavailable(RuntimeError):
    """Raised when no Gemini model could answer this request (caller falls back to Ollama)."""


# --------------------------------------------------------------------------- #
# Connectivity
# --------------------------------------------------------------------------- #

class NetworkMonitor:
    """Cheap, cached 'can I reach Gemini?' check."""

    def __init__(self, host=GEMINI_HOST, port=443, timeout=2.0, cache_seconds=5.0):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.cache_seconds = cache_seconds
        self._online = True
        self._checked_at = 0.0
        self._lock = threading.Lock()

    def is_online(self, force: bool = False) -> bool:
        with self._lock:
            now = time.monotonic()
            if not force and (now - self._checked_at) < self.cache_seconds:
                return self._online
        online = self._probe()
        with self._lock:
            self._online = online
            self._checked_at = time.monotonic()
        return online

    def mark_offline(self):
        """Called when a real request fails with a connection error."""
        with self._lock:
            self._online = False
            self._checked_at = time.monotonic()

    def _probe(self) -> bool:
        try:
            with socket.create_connection((self.host, self.port), timeout=self.timeout):
                return True
        except OSError:
            return False


# --------------------------------------------------------------------------- #
# Per-model cool-down (stops us hammering a model that is down / does not exist)
# --------------------------------------------------------------------------- #

class ModelHealth:
    def __init__(self):
        self._until: dict[str, float] = {}
        self._reason: dict[str, str] = {}
        self._lock = threading.Lock()

    def available(self, model: str) -> bool:
        with self._lock:
            return time.monotonic() >= self._until.get(model, 0.0)

    def cool_down(self, model: str, seconds: float, reason: str = ""):
        with self._lock:
            self._until[model] = time.monotonic() + seconds
            self._reason[model] = reason

    def clear(self, model: str):
        with self._lock:
            self._until.pop(model, None)
            self._reason.pop(model, None)

    def summary(self) -> str:
        now = time.monotonic()
        with self._lock:
            parts = [
                f"{model}: {self._reason.get(model) or 'failing'} (retry in {until - now:.0f}s)"
                for model, until in self._until.items()
                if until > now
            ]
        return "; ".join(parts)


# --------------------------------------------------------------------------- #
# Hybrid client
# --------------------------------------------------------------------------- #

# Words ignored when matching a request to tools (they appear in almost every tool name).
_STOP_WORDS = {
    "the", "a", "an", "to", "of", "and", "or", "for", "my", "me", "please", "can", "you",
    "is", "it", "in", "on", "at", "what", "whats", "how", "do", "i", "this", "that", "with",
    "show", "tell", "give", "get", "check", "list", "are", "there", "now", "from", "be",
}

# Everyday words -> the words tool names/descriptions actually use.
_SYNONYMS = {
    "ram": "memory", "memory": "ram", "cpu": "processor", "battery": "power",
    "wifi": "network", "internet": "network online", "ip": "network", "disk": "storage",
    "drive": "storage", "space": "storage", "app": "application launch installed",
    "application": "launch", "open": "launch", "start": "launch", "run": "launch",
    "close": "terminate close", "kill": "terminate", "quit": "terminate",
    "sound": "volume", "mute": "volume", "music": "media", "song": "media",
    "play": "media", "pause": "media", "screenshot": "capture", "remind": "reminder",
    "note": "notes", "file": "files", "folder": "path", "delete": "trash",
    "shutdown": "power", "restart": "power", "sleep": "power", "paste": "clipboard",
    "copy": "clipboard copy", "website": "url site", "browser": "url site profile", "google": "url site",
    "youtube": "url site", "brave": "profile browser", "chrome": "profile browser",
    "edge": "profile browser", "profile": "profile browser", "account": "profile browser", "find": "search", "task": "process", "status": "system overview",
    "tab": "tab browser site", "search": "search tab site", "type": "type text", "write": "type text",
    "press": "keys press", "key": "keys press", "screen": "screen state windows", "see": "screen state",
    "look": "screen state", "window": "window screen state", "current": "screen state tab",
    "health": "system", "performance": "system", "temp": "temp clean",
}

_DEFAULT_CORE_TOOLS = (
    "get_system_overview,launch_application,open_site,get_screen_state,search_in_open_tab,open_url,list_installed_apps,"
    "set_master_volume,media_control,check_internet,list_processes,open_path"
)


class HybridChatClient:
    def __init__(
        self,
        gemini_api_key: str,
        gemini_model: str,
        ollama_model: str,
        ollama_host: str = "http://localhost:11434",
        gemini_fallbacks: list[str] | None = None,
    ):
        self.gemini = OpenAI(
            api_key=gemini_api_key,
            base_url=GEMINI_BASE_URL,
            timeout=openai.Timeout(
                _env_float("GEMINI_TIMEOUT", 60.0),
                connect=_env_float("GEMINI_CONNECT_TIMEOUT", 20.0),
            ),
            # We do our own retry / fallback; the SDK's silent retries just add delay.
            max_retries=0,
        )
        self.ollama = ollama.Client(host=ollama_host, timeout=_env_float("OLLAMA_TIMEOUT", 180.0))

        # Chain of Gemini models: the one from .env first, then the fallbacks.
        if gemini_fallbacks is None:
            gemini_fallbacks = _split_models(
                os.getenv("GEMINI_FALLBACK_MODELS", DEFAULT_GEMINI_FALLBACKS)
            )
        chain = []
        for name in [gemini_model, *gemini_fallbacks]:
            name = (name or "").strip().removeprefix("models/")
            if name and name not in chain:
                chain.append(name)
        self.gemini_models = chain
        self.gemini_model = chain[0]  # preferred model (kept for compatibility)
        self.active_model = None

        self.ollama_model = ollama_model
        self.ollama_keep_alive = os.getenv("OLLAMA_KEEP_ALIVE", "30m")
        self.ollama_max_tools = _env_int("OLLAMA_MAX_TOOLS", 12)
        self.core_tools = _split_models(os.getenv("OLLAMA_CORE_TOOLS", _DEFAULT_CORE_TOOLS))

        self.gemini_retries = max(0, _env_int("GEMINI_RETRIES", 2))
        self.gemini_budget = _env_float("GEMINI_BUDGET", 40.0)  # seconds before giving up

        self.network = NetworkMonitor()
        self.health = ModelHealth()

        self.active_provider = None
        self.last_error = None
        self._announced = None
        self._notified: dict[str, float] = {}
        self._notify_lock = threading.Lock()

    # ------------------------------------------------------------------ #
    # Messages to the user
    # ------------------------------------------------------------------ #

    def _announce(self, provider: str, detail: str = ""):
        key = (provider, detail if provider == "gemini" else "")
        if self._announced != key:
            self._announced = key
            if provider == "gemini":
                print(f"\n[Candy] Using Gemini ({detail}) - online.")
            else:
                print(f"\n[Candy] Using local Ollama ({self.ollama_model})"
                      f"{f' - {detail}' if detail else ''}.")

    def _notify(self, key: str, text: str, every: float = 60.0):
        """Print a warning, but not more than once per `every` seconds for the same key."""
        now = time.monotonic()
        with self._notify_lock:
            if now - self._notified.get(key, -1e9) < every:
                return
            self._notified[key] = now
        print(f"\n[Candy] {text}")

    # ------------------------------------------------------------------ #
    # Small helpers
    # ------------------------------------------------------------------ #

    @staticmethod
    def _new_call_id() -> str:
        return f"call_{uuid.uuid4().hex[:12]}"

    @staticmethod
    def _to_dict_args(arguments) -> dict:
        if isinstance(arguments, dict):
            return arguments
        if isinstance(arguments, Mapping):
            return dict(arguments)
        if isinstance(arguments, str):
            try:
                parsed = json.loads(arguments) if arguments.strip() else {}
            except ValueError:
                return {}
            return parsed if isinstance(parsed, dict) else {}
        return {}

    @staticmethod
    def _to_json_args(arguments) -> str:
        if isinstance(arguments, str):
            return arguments if arguments.strip() else "{}"
        try:
            return json.dumps(arguments or {}, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            return "{}"

    @staticmethod
    def _get(obj, key, default=None):
        if isinstance(obj, dict):
            return obj.get(key, default)
        return getattr(obj, key, default)

    @classmethod
    def _call_parts(cls, call):
        function = cls._get(call, "function")
        return (
            cls._get(function, "name"),
            cls._get(function, "arguments"),
            cls._get(call, "id"),
        )

    @staticmethod
    def _gemini_major(model: str) -> int:
        match = re.match(r"gemini-(\d+)", model or "")
        return int(match.group(1)) if match else 0

    def _needs_signature(self, model: str) -> bool:
        return self._gemini_major(model) >= 3

    def _supports_reasoning_effort(self, model: str) -> bool:
        return self._gemini_major(model) >= 3 or (model or "").startswith("gemini-2.5")

    # ------------------------------------------------------------------ #
    # Message conversion
    # ------------------------------------------------------------------ #

    @staticmethod
    def _real_signature(call, model: str):
        """The thought signature stored on a call, if it came from this very model."""
        extra = HybridChatClient._get(call, "extra_content")
        if isinstance(extra, Mapping):
            google = extra.get("google")
            signature = google.get("thought_signature") if isinstance(google, Mapping) else None
            origin = extra.get("_origin")
            if signature and (origin is None or origin == model):
                return signature
        return None

    def _messages_for_gemini(self, messages, model):
        out = []
        pending = []  # [(call_id, name)] for tool results that have no id of their own
        needs_signature = self._needs_signature(model)

        for msg in messages:
            role = self._get(msg, "role")
            content = self._get(msg, "content", "") or ""

            if role == "assistant":
                calls = self._get(msg, "tool_calls") or []
                if not calls and not content:
                    continue  # an empty assistant turn is rejected by Gemini
                item = {"role": "assistant", "content": content}
                if calls:
                    converted = []
                    for index, call in enumerate(calls):
                        name, arguments, call_id = self._call_parts(call)
                        call_id = call_id or self._new_call_id()
                        pending.append((call_id, name))
                        entry = {
                            "id": call_id,
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": self._to_json_args(arguments),
                            },
                        }
                        if needs_signature:
                            signature = self._real_signature(call, model)
                            if signature is None and index == 0:
                                signature = THOUGHT_SIGNATURE_BYPASS
                            if signature:
                                entry["extra_content"] = {
                                    "google": {"thought_signature": signature}
                                }
                        converted.append(entry)
                    item["tool_calls"] = converted
                    if not content:
                        item["content"] = None
                out.append(item)

            elif role == "tool":
                name = self._get(msg, "name") or self._get(msg, "tool_name")
                call_id = self._get(msg, "tool_call_id")

                if call_id:
                    pending = [p for p in pending if p[0] != call_id]
                elif pending:
                    index = next(
                        (i for i, p in enumerate(pending) if p[1] == name), 0
                    )
                    call_id, matched_name = pending.pop(index)
                    name = name or matched_name
                else:
                    call_id = self._new_call_id()

                out.append({
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": name or "unknown",
                    "content": content if isinstance(content, str) else json.dumps(content, default=str),
                })

            else:  # system / user
                out.append({"role": role, "content": content})

        return out

    def _messages_for_ollama(self, messages):
        out = []
        for msg in messages:
            role = self._get(msg, "role")
            content = self._get(msg, "content", "") or ""

            if role == "assistant":
                item = {"role": "assistant", "content": content}
                calls = self._get(msg, "tool_calls") or []
                if calls:
                    converted = []
                    for call in calls:
                        name, arguments, _ = self._call_parts(call)
                        converted.append({
                            "function": {
                                "name": name,
                                "arguments": self._to_dict_args(arguments),
                            }
                        })
                    item["tool_calls"] = converted
                out.append(item)

            elif role == "tool":
                name = self._get(msg, "tool_name") or self._get(msg, "name") or "unknown"
                out.append({
                    "role": "tool",
                    "tool_name": name,
                    "content": content if isinstance(content, str) else json.dumps(content, default=str),
                })

            else:
                out.append({"role": role, "content": content})
        return out

    # ------------------------------------------------------------------ #
    # Tool schema handling
    # ------------------------------------------------------------------ #

    @classmethod
    def _clean_schema(cls, schema):
        if isinstance(schema, list):
            return [cls._clean_schema(s) for s in schema]
        if not isinstance(schema, dict):
            return schema

        cleaned = {}
        for key, value in schema.items():
            if key in _GEMINI_BAD_SCHEMA_KEYS:
                continue
            if key == "const":
                cleaned["enum"] = [value]
                continue
            if key == "properties" and isinstance(value, dict):
                cleaned[key] = {k: cls._clean_schema(v) for k, v in value.items()}
            else:
                cleaned[key] = cls._clean_schema(value)

        if "required" in cleaned:
            props = cleaned.get("properties") or {}
            cleaned["required"] = [r for r in cleaned["required"] if r in props]
            if not cleaned["required"]:
                del cleaned["required"]
        return cleaned

    def _tools_for_gemini(self, tools):
        if not tools:
            return None
        out = []
        for tool in tools:
            tool = copy.deepcopy(tool)
            function = tool.get("function") or {}
            params = self._clean_schema(function.get("parameters") or {})
            # Gemini rejects an OBJECT with no properties -> omit parameters entirely.
            if not params.get("properties"):
                function.pop("parameters", None)
            else:
                function["parameters"] = params
            tool["function"] = function
            out.append(tool)
        return out

    @staticmethod
    def _tokens(text: str) -> set[str]:
        words = re.findall(r"[a-z0-9]+", (text or "").lower())
        return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words} - _STOP_WORDS

    @classmethod
    def _expand(cls, tokens: set[str]) -> set[str]:
        expanded = set(tokens)
        for token in tokens:
            expanded |= cls._tokens(_SYNONYMS.get(token, ""))
        return expanded

    @staticmethod
    def _matches(a: str, b: str) -> bool:
        if a == b:
            return True
        return len(a) >= 4 and len(b) >= 4 and (a.startswith(b) or b.startswith(a))

    def _select_ollama_tools(self, messages, tools):
        """
        Send Ollama only the tools that look relevant. All 51 schemas are ~4,300 tokens that
        a small local model has to re-read on every round; ~12 schemas are ~1,000.
        Set OLLAMA_MAX_TOOLS=0 to send every tool.
        """
        limit = self.ollama_max_tools
        if not tools or limit <= 0 or len(tools) <= limit:
            return tools

        # Latest user request + names of tools already used in this turn.
        last_user_index = -1
        for i in range(len(messages) - 1, -1, -1):
            if self._get(messages[i], "role") == "user":
                last_user_index = i
                break
        request_text = self._get(messages[last_user_index], "content", "") if last_user_index >= 0 else ""
        used = set()
        for msg in messages[max(last_user_index, 0):]:
            if self._get(msg, "role") == "assistant":
                for call in self._get(msg, "tool_calls") or []:
                    name = self._call_parts(call)[0]
                    if name:
                        used.add(name)

        query = self._expand(self._tokens(request_text))

        scored = []
        for index, tool in enumerate(tools):
            function = tool.get("function") or {}
            name = function.get("name") or ""
            name_tokens = self._tokens(name.replace("_", " "))
            desc_tokens = self._tokens(function.get("description") or "")
            score = 0
            for q in query:
                if any(self._matches(q, t) for t in name_tokens):
                    score += 3
                elif any(self._matches(q, t) for t in desc_tokens):
                    score += 1
            scored.append((score, index, name))

        ranked = [s for s in sorted(scored, key=lambda s: (-s[0], s[1])) if s[0] > 0][:limit]
        chosen = {name for _, _, name in ranked}

        if len(chosen) < 5:  # nothing matched well (small talk etc.): add the everyday tools
            for name in self.core_tools:
                chosen.add(name)
                if len(chosen) >= 5:
                    break
        chosen |= used

        selected = [t for t in tools if (t.get("function") or {}).get("name") in chosen]
        return selected or tools

    # ------------------------------------------------------------------ #
    # Response normalisation
    # ------------------------------------------------------------------ #

    @staticmethod
    def _extra_content(call, model):
        extra = getattr(call, "extra_content", None)
        if extra is None:
            extra = (getattr(call, "model_extra", None) or {}).get("extra_content")
        if isinstance(extra, Mapping):
            extra = dict(extra)
            extra["_origin"] = model
            return extra
        return None

    @staticmethod
    def _normalize_gemini_response(response, model):
        if not getattr(response, "choices", None):
            raise ValueError("Gemini returned no choices (blocked or empty reply)")
        message = response.choices[0].message
        tool_calls = []
        for call in message.tool_calls or []:
            item = {
                "id": call.id or HybridChatClient._new_call_id(),
                "type": "function",
                "function": {
                    "name": call.function.name,
                    "arguments": call.function.arguments or "{}",
                },
            }
            extra = HybridChatClient._extra_content(call, model)
            if extra:
                item["extra_content"] = extra  # thought signature: must go back to Gemini 3
            tool_calls.append(item)

        content = message.content or ""
        if not content and not tool_calls:
            raise ValueError("Gemini returned an empty reply")
        return {
            "message": {
                "role": "assistant",
                "content": content,
                "tool_calls": tool_calls,
            }
        }

    def _normalize_ollama_response(self, response):
        if isinstance(response, tuple):
            response = response[0]

        message = self._get(response, "message")
        if message is None:
            raise RuntimeError("Ollama returned an invalid response.")

        tool_calls = []
        for call in self._get(message, "tool_calls") or []:
            name, arguments, call_id = self._call_parts(call)
            tool_calls.append({
                "id": call_id or self._new_call_id(),
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": self._to_dict_args(arguments),
                },
            })

        return {
            "message": {
                "role": self._get(message, "role", "assistant") or "assistant",
                "content": self._get(message, "content", "") or "",
                "tool_calls": tool_calls,
            }
        }

    # ------------------------------------------------------------------ #
    # Gemini
    # ------------------------------------------------------------------ #

    @staticmethod
    def _short_error(error) -> str:
        body = getattr(error, "body", None)
        if isinstance(body, list) and body:
            body = body[0]
        message = None
        if isinstance(body, Mapping):
            inner = body.get("error", body)
            if isinstance(inner, Mapping):
                message = inner.get("message")
        message = message or getattr(error, "message", None) or str(error)
        return " ".join(str(message).split())[:220]

    @staticmethod
    def _retry_after(error):
        try:
            value = error.response.headers.get("retry-after")
            return float(value) if value is not None else None
        except (AttributeError, TypeError, ValueError):
            return None

    def _build_gemini_request(self, model, kwargs):
        request = {
            "model": model,
            "messages": self._messages_for_gemini(kwargs["messages"], model),
        }

        tools = self._tools_for_gemini(kwargs.get("tools"))
        if tools:
            request["tools"] = tools

        # Google recommends leaving temperature at its default for Gemini 3 (low values can
        # cause looping), so it is only sent to older models unless GEMINI_TEMPERATURE is set.
        options = kwargs.get("options") or {}
        temperature = os.getenv("GEMINI_TEMPERATURE", "").strip()
        if temperature:
            try:
                request["temperature"] = float(temperature)
            except ValueError:
                pass
        elif self._gemini_major(model) < 3:
            value = kwargs.get("temperature", options.get("temperature"))
            if value is not None:
                request["temperature"] = value

        effort = os.getenv("GEMINI_REASONING_EFFORT", "low").strip().lower()
        if effort and effort not in {"off", "none"} and self._supports_reasoning_effort(model):
            request["reasoning_effort"] = effort  # much faster replies, fine for tool use

        return request

    def _request_model(self, model, kwargs, started):
        """One model: retry transient failures briefly. Raises the last SDK error."""
        request = self._build_gemini_request(model, kwargs)
        optional_stripped = False
        retries = 0
        connection_retried = False

        while True:
            try:
                response = self.gemini.chat.completions.create(**request, stream=False)
                return self._normalize_gemini_response(response, model)

            except openai.APIStatusError as error:
                status = error.status_code
                # A model that does not understand an optional setting: drop it, try once more.
                if (
                    status == 400
                    and not optional_stripped
                    and ("reasoning_effort" in request or "temperature" in request)
                ):
                    optional_stripped = True
                    request.pop("reasoning_effort", None)
                    request.pop("temperature", None)
                    continue

                if (
                    status in _TRANSIENT_STATUS
                    and retries < self.gemini_retries
                    and (time.monotonic() - started) < self.gemini_budget
                ):
                    delay = min(0.8 * (2 ** retries), 4.0) + random.uniform(0.0, 0.4)
                    retry_after = self._retry_after(error)
                    if retry_after is not None:
                        if retry_after > 6:  # asked to wait long: don't block, switch model
                            raise
                        delay = max(delay, retry_after)
                    retries += 1
                    time.sleep(delay)
                    continue
                raise

            except (openai.APITimeoutError, openai.APIConnectionError):
                if not connection_retried and (time.monotonic() - started) < self.gemini_budget:
                    connection_retried = True
                    time.sleep(1.0)
                    continue
                raise

    def _status_cooldown(self, model, error):
        """Decide how long to avoid this model after a failure. Returns 'fatal' if all models."""
        status = error.status_code
        text = self._short_error(error)

        if status == 404:
            self.health.cool_down(model, 1800, "not available (404)")
            self._notify(f"404:{model}",
                         f"Gemini model '{model}' not found for this API key (HTTP 404): {text}")
        elif status in (401, 403):
            for name in self.gemini_models:
                self.health.cool_down(name, 600, f"key rejected ({status})")
            self._notify("auth",
                         f"Gemini rejected the API key (HTTP {status}): {text}. "
                         "Check GEMINI_API_KEY in .env.")
            return "fatal"
        elif status == 429:
            wait = min(self._retry_after(error) or 60.0, 300.0)
            self.health.cool_down(model, wait, "rate limited (429)")
            self._notify(f"429:{model}", f"Gemini '{model}' rate limited (HTTP 429): {text}")
        elif status in _TRANSIENT_STATUS:
            self.health.cool_down(model, 45, f"overloaded ({status})")
            self._notify(f"{status}:{model}",
                         f"Gemini '{model}' overloaded/unavailable (HTTP {status}): {text}",
                         every=30.0)
        elif status == 400:
            self.health.cool_down(model, 10, "bad request (400)")
            self._notify(f"400:{model}", f"Gemini '{model}' rejected the request (HTTP 400): {text}")
        else:
            self.health.cool_down(model, 30, f"error {status}")
            self._notify(f"{status}:{model}", f"Gemini '{model}' error (HTTP {status}): {text}")
        return "model"

    def _call_gemini(self, kwargs):
        candidates = [m for m in self.gemini_models if self.health.available(m)]
        if not candidates:
            raise GeminiUnavailable(f"all Gemini models are cooling down - {self.health.summary()}")

        started = time.monotonic()
        failures = []

        for index, model in enumerate(candidates):
            if index and (time.monotonic() - started) > self.gemini_budget:
                failures.append("time budget used up")
                break
            try:
                result = self._request_model(model, kwargs, started)
                self.health.clear(model)
                self.active_model = model
                return result

            except openai.APIStatusError as error:
                failures.append(f"{model}: HTTP {error.status_code} {self._short_error(error)}")
                if self._status_cooldown(model, error) == "fatal":
                    break

            except openai.APITimeoutError:
                self.health.cool_down(model, 30, "timed out")
                failures.append(f"{model}: timed out")
                self._notify(f"timeout:{model}", f"Gemini '{model}' timed out.")

            except openai.APIConnectionError as error:
                self.network.mark_offline()
                failures.append(f"{model}: connection error ({error})")
                break  # no point trying other models without a connection

            except (ValueError, AttributeError, IndexError, TypeError, KeyError) as error:
                self.health.cool_down(model, 5, "bad reply")
                failures.append(f"{model}: unusable reply ({error})")

        raise GeminiUnavailable("; ".join(failures) or "no Gemini model answered")

    # ------------------------------------------------------------------ #
    # Ollama
    # ------------------------------------------------------------------ #

    def _ollama_request(self, kwargs, stream: bool):
        messages = kwargs["messages"]
        request = {
            "model": self.ollama_model,
            "messages": self._messages_for_ollama(messages),
            "stream": stream,
        }
        tools = self._select_ollama_tools(messages, kwargs.get("tools"))
        if tools:
            request["tools"] = tools

        options = dict(kwargs.get("options") or {})
        num_ctx = _env_int("OLLAMA_NUM_CTX", 0)
        if num_ctx > 0:
            options["num_ctx"] = num_ctx
        if options:
            request["options"] = options

        request["keep_alive"] = kwargs.get("keep_alive") or self.ollama_keep_alive
        return request

    def _both_failed(self, gemini_error, ollama_error) -> str:
        return (
            f"Gemini unavailable ({gemini_error}) and local Ollama failed ({ollama_error}). "
            f"Is `ollama serve` running and is the model '{self.ollama_model}' pulled?"
        )

    def _call_ollama(self, kwargs, gemini_error=None):
        try:
            return self._normalize_ollama_response(
                self.ollama.chat(**self._ollama_request(kwargs, stream=False))
            )
        except Exception as error:
            raise RuntimeError(self._both_failed(gemini_error, error)) from error

    def _stream_ollama(self, kwargs, gemini_error=None):
        """Yield Ollama chunks as they arrive, so the first words show up immediately."""
        try:
            for chunk in self.ollama.chat(**self._ollama_request(kwargs, stream=True)):
                yield self._normalize_ollama_response(chunk)
        except Exception as error:
            raise RuntimeError(self._both_failed(gemini_error, error)) from error

    def warm_up_ollama(self):
        """Load the local model into memory in the background so the first offline reply is fast."""
        def work():
            try:
                self.ollama.generate(
                    model=self.ollama_model, prompt="", keep_alive=self.ollama_keep_alive
                )
            except Exception as error:  # Ollama not running yet: nothing to warm up
                logger.info("Ollama warm-up skipped: %s", error)

        threading.Thread(target=work, name="ollama-warmup", daemon=True).start()

    # ------------------------------------------------------------------ #
    # Public API (same shape the agent already uses)
    # ------------------------------------------------------------------ #

    def chat(self, *, stream=False, **kwargs):
        if "messages" not in kwargs:
            raise ValueError("chat() requires 'messages'.")

        normalized = None
        gemini_error = None

        if self.network.is_online():
            try:
                normalized = self._call_gemini(kwargs)
                self.active_provider = "gemini"
                self.last_error = None
                self._announce("gemini", self.active_model or self.gemini_model)
            except Exception as error:  # never let a Gemini problem crash Candy
                gemini_error = error
                self.last_error = str(error)
                logger.info("Gemini request failed: %s", error)
        else:
            gemini_error = ConnectionError("no internet connection")

        if normalized is not None:
            return iter([normalized]) if stream else normalized

        self.active_provider = "ollama"
        self._announce("ollama", str(gemini_error)[:160] if gemini_error else "")
        if stream:
            return self._stream_ollama(kwargs, gemini_error)
        return self._call_ollama(kwargs, gemini_error)

    def status(self) -> dict:
        return {
            "online": self.network.is_online(),
            "active_provider": self.active_provider,
            "active_gemini_model": self.active_model,
            "gemini_chain": list(self.gemini_models),
            "cooling_down": self.health.summary(),
            "last_error": self.last_error,
        }


# --------------------------------------------------------------------------- #
# Candy wrapper
# --------------------------------------------------------------------------- #

class CandyLLM:
    def __init__(self, model=None, provider=None):
        api_key = os.getenv("GEMINI_API_KEY")
        gemini_model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
        ollama_model = os.getenv("OLLAMA_MODEL", "qwen2.5:3b")
        ollama_host = os.getenv("OLLAMA_HOST", "http://localhost:11434")

        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is missing from your .env file.")

        # `model` (if given) overrides the *Gemini* model only. The local model always
        # comes from OLLAMA_MODEL.
        self.model = model or gemini_model
        self.provider = "hybrid"

        self.client = HybridChatClient(
            gemini_api_key=api_key,
            gemini_model=self.model,
            ollama_model=ollama_model,
            ollama_host=ollama_host,
        )

    def warm_up(self):
        """Pre-load the local model (set OLLAMA_PRELOAD=0 in .env to disable)."""
        if os.getenv("OLLAMA_PRELOAD", "1").strip().lower() not in {"0", "false", "no", "off"}:
            self.client.warm_up_ollama()

    def generate_response(self, prompt: str) -> str:
        try:
            response = self.client.chat(
                messages=[{"role": "user", "content": prompt}]
            )
            return response["message"]["content"]
        except Exception as error:
            return f"LLM error: {error}"