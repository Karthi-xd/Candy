"""
tool_registry.py

A validated, thread-safe registry of tools that an LLM agent may call.

Public API kept from the original version (drop-in compatible):
    ToolRegistry.register(name, description, parameters, function, requires_confirmation=False)
    ToolRegistry.get_tool(name)
    ToolRegistry.get_available_tools()
    ToolRegistry.execute(name, arguments, confirmed=False)

    * Schemas are compiled once at registration, so every call is a fast closure walk.
    * Full recursive validation: nested objects/arrays, enum, const, anyOf, min/max,
      length, pattern, uniqueItems, multipleOf, additionalProperties, defaults.
    * Unsupported schema keywords fail loudly at registration instead of being ignored.
    * All validation errors are reported at once, with paths (good feedback for an LLM).
    * Function signature is checked against the schema at registration.
    * Arguments may be a dict, a JSON string, or None (for no-argument tools).
    * Optional, safe coercion of sloppy LLM output ("5" -> 5, "true" -> True).
    * Async tools (aexecute), non-raising variants (execute_safe / aexecute_safe).
    * Confirmation callback hook, strict `confirmed is True` check.
    * Exceptions inherit from the same built-ins as before (ValueError, TypeError,
      PermissionError), so existing `except` blocks keep working.
    * Exporters for OpenAI/Ollama and Anthropic tool formats.
"""

from __future__ import annotations

import asyncio
import copy
import difflib
import inspect
import json
import logging
import math
import re
import threading
from dataclasses import dataclass, field
from typing import Any, Callable

log = logging.getLogger(__name__)

__all__ = [
    "ToolRegistry",
    "Tool",
    "ToolError",
    "ToolRegistrationError",
    "ToolSchemaError",
    "ToolNotFoundError",
    "ToolValidationError",
    "ToolConfirmationRequired",
    "ToolExecutionError",
]


# --------------------------------------------------------------------------- #
# Exceptions (each also inherits the built-in the original code raised)
# --------------------------------------------------------------------------- #

class ToolError(Exception):
    """Base class for every error raised by the registry itself."""
    code = "tool_error"


class ToolRegistrationError(ToolError, ValueError, TypeError):
    code = "registration_error"


class ToolSchemaError(ToolRegistrationError):
    code = "invalid_schema"


class ToolNotFoundError(ToolError, ValueError):
    code = "unknown_tool"


class ToolValidationError(ToolError, ValueError, TypeError):
    """Arguments did not match the tool schema. `.errors` lists every problem."""
    code = "invalid_arguments"

    def __init__(self, tool, errors):
        self.tool = tool
        self.errors = [{"path": p or "arguments", "message": m} for p, m in errors]
        detail = "; ".join(f"{e['path']}: {e['message']}" for e in self.errors)
        super().__init__(f"Invalid arguments for tool '{tool}': {detail}")


class ToolConfirmationRequired(ToolError, PermissionError):
    """The tool needs human approval. `.tool` and `.arguments` describe the pending call."""
    code = "confirmation_required"
    tool = None
    arguments = None


class ToolExecutionError(ToolError, RuntimeError):
    code = "execution_error"


# --------------------------------------------------------------------------- #
# Schema compiler
# --------------------------------------------------------------------------- #

_MISS = object()
_NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _json_type_name(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, int):
        return "integer"
    if isinstance(v, float):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, (list, tuple)):
        return "array"
    if isinstance(v, dict):
        return "object"
    return type(v).__name__


def _short(v, limit=40):
    text = repr(v)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _is_integer(v):
    if isinstance(v, bool):
        return False
    if isinstance(v, int):
        return True
    return isinstance(v, float) and math.isfinite(v) and v.is_integer()


def _is_number(v):
    if isinstance(v, bool):
        return False
    if isinstance(v, int):
        return True
    return isinstance(v, float) and math.isfinite(v)


_CHECKS = {
    "string": lambda v: isinstance(v, str),
    "integer": _is_integer,
    "number": _is_number,
    "boolean": lambda v: isinstance(v, bool),
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, (list, tuple)),
    "null": lambda v: v is None,
}

_TYPED_KEYS = frozenset({
    "type", "minLength", "maxLength", "pattern",
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
    "items", "minItems", "maxItems", "uniqueItems",
    "properties", "required", "additionalProperties",
})
_SUPPORTED = _TYPED_KEYS | {"enum", "const", "anyOf"}
_ANNOTATIONS = frozenset({
    "description", "title", "default", "examples", "$comment", "$schema",
    "$id", "deprecated", "readOnly", "writeOnly", "format",
})


def _same(a, b):
    """Equality that does not treat True == 1."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    return a == b


def _coerce(t, v):
    """Best-effort conversion of sloppy LLM output. Returns _MISS when not possible."""
    if isinstance(v, str):
        s = v.strip()
        if t == "integer":
            try:
                return int(s)
            except ValueError:
                try:
                    f = float(s)
                except ValueError:
                    return _MISS
                return int(f) if math.isfinite(f) and f.is_integer() else _MISS
        if t == "number":
            try:
                f = float(s)
            except ValueError:
                return _MISS
            return f if math.isfinite(f) else _MISS
        if t == "boolean":
            low = s.lower()
            if low in ("true", "false"):
                return low == "true"
            return _MISS
        if t == "null":
            return None if s.lower() in ("null", "none") else _MISS
        if t in ("array", "object"):
            try:
                parsed = json.loads(s)
            except ValueError:
                return _MISS
            return parsed if _CHECKS[t](parsed) else _MISS
        return _MISS
    if t == "string" and _is_number(v):
        return str(v)
    return _MISS


def _passthrough(value, path, errors):
    return value


def _chain(steps):
    steps = tuple(steps)

    def run(value, path, errors):
        for step in steps:
            before = len(errors)
            value = step(value, path, errors)
            if len(errors) != before:  # stop at first failing step, avoid cascades
                break
        return value

    return run


def _opt_int(schema, key, where):
    v = schema.get(key)
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        raise ToolSchemaError(f"{where}: '{key}' must be a non-negative integer")
    return v


def _opt_num(schema, key, where):
    v = schema.get(key)
    if v is None:
        return None
    if not _is_number(v):
        raise ToolSchemaError(f"{where}: '{key}' must be a finite number")
    return v


class _Compiler:
    def __init__(self, coerce):
        self.coerce = coerce

    # -- entry points ------------------------------------------------------ #

    def compile(self, schema, where, *, root=False):
        if not isinstance(schema, dict):
            raise ToolSchemaError(
                f"{where}: schema must be a dict, got {type(schema).__name__}"
            )
        unknown = set(schema) - _SUPPORTED - _ANNOTATIONS
        if unknown:
            raise ToolSchemaError(
                f"{where}: unsupported schema keyword(s) {sorted(unknown)}"
            )

        steps = []
        if root or any(k in schema for k in _TYPED_KEYS):
            steps.append(self._typed(schema, where, root))
        if "const" in schema:
            steps.append(self._const(schema["const"]))
        if "enum" in schema:
            steps.append(self._enum(schema["enum"], where))
        if "anyOf" in schema:
            steps.append(self._any_of(schema["anyOf"], where))

        if not steps:
            return _passthrough
        return steps[0] if len(steps) == 1 else _chain(steps)

    # -- type handling ----------------------------------------------------- #

    def _typed(self, schema, where, root):
        declared = schema.get("type")
        if declared is None:
            types = None
        else:
            types = (declared,) if isinstance(declared, str) else tuple(declared)
            if not types or any(not isinstance(t, str) or t not in _CHECKS for t in types):
                raise ToolSchemaError(
                    f"{where}: invalid 'type' {declared!r} (allowed: {sorted(_CHECKS)})"
                )

        subs = {}
        s = self._string_step(schema, where)
        if s:
            subs["string"] = s
        n = self._numeric_step(schema, where)
        if n:
            subs["integer"] = subs["number"] = n
        a = self._array_step(schema, where)
        if a:
            subs["array"] = a
        o = self._object_step(schema, where, root)
        if o:
            subs["object"] = o

        coerce = self.coerce
        if types is None:
            expected = "any value"

            def match(value):
                return _json_type_name(value), value
        else:
            expected = " or ".join(types)
            checks = tuple((t, _CHECKS[t]) for t in types)

            def match(value):
                for t, check in checks:
                    if check(value):
                        if t == "integer" and type(value) is float:
                            value = int(value)
                        return t, value
                if coerce:
                    for t in types:
                        new = _coerce(t, value)
                        if new is not _MISS:
                            return t, new
                return None

        def step(value, path, errors):
            matched = match(value)
            if matched is None:
                errors.append(
                    (path, f"expected {expected}, got {_json_type_name(value)} ({_short(value)})")
                )
                return value
            t, value = matched
            sub = subs.get(t)
            return sub(value, path, errors) if sub is not None else value

        return step

    # -- per-type constraint steps ---------------------------------------- #

    def _string_step(self, schema, where):
        lo = _opt_int(schema, "minLength", where)
        hi = _opt_int(schema, "maxLength", where)
        pattern = schema.get("pattern")
        rx = None
        if pattern is not None:
            if not isinstance(pattern, str):
                raise ToolSchemaError(f"{where}: 'pattern' must be a string")
            try:
                rx = re.compile(pattern)
            except re.error as exc:
                raise ToolSchemaError(f"{where}: invalid pattern {pattern!r}: {exc}") from None
        if lo is None and hi is None and rx is None:
            return None

        def step(v, path, errors):
            if lo is not None and len(v) < lo:
                errors.append((path, f"must be at least {lo} character(s) long"))
            if hi is not None and len(v) > hi:
                errors.append((path, f"must be at most {hi} character(s) long"))
            if rx is not None and not rx.search(v):
                errors.append((path, f"must match pattern {pattern!r}"))
            return v

        return step

    def _numeric_step(self, schema, where):
        mn = _opt_num(schema, "minimum", where)
        mx = _opt_num(schema, "maximum", where)
        emn = _opt_num(schema, "exclusiveMinimum", where)
        emx = _opt_num(schema, "exclusiveMaximum", where)
        mult = _opt_num(schema, "multipleOf", where)
        if mult is not None and mult <= 0:
            raise ToolSchemaError(f"{where}: 'multipleOf' must be greater than 0")
        if all(x is None for x in (mn, mx, emn, emx, mult)):
            return None

        def step(v, path, errors):
            if mn is not None and v < mn:
                errors.append((path, f"must be >= {mn}"))
            if mx is not None and v > mx:
                errors.append((path, f"must be <= {mx}"))
            if emn is not None and v <= emn:
                errors.append((path, f"must be > {emn}"))
            if emx is not None and v >= emx:
                errors.append((path, f"must be < {emx}"))
            if mult is not None:
                if isinstance(v, int) and isinstance(mult, int):
                    bad = v % mult != 0
                else:
                    q = v / mult
                    bad = abs(q - round(q)) > 1e-9
                if bad:
                    errors.append((path, f"must be a multiple of {mult}"))
            return v

        return step

    def _array_step(self, schema, where):
        lo = _opt_int(schema, "minItems", where)
        hi = _opt_int(schema, "maxItems", where)
        unique = schema.get("uniqueItems", False)
        if not isinstance(unique, bool):
            raise ToolSchemaError(f"{where}: 'uniqueItems' must be a boolean")
        item_v = None
        if "items" in schema:
            item_v = self.compile(schema["items"], f"{where}.items")
            if item_v is _passthrough:
                item_v = None
        if lo is None and hi is None and not unique and item_v is None:
            return None

        def step(v, path, errors):
            n = len(v)
            if lo is not None and n < lo:
                errors.append((path, f"must contain at least {lo} item(s)"))
            if hi is not None and n > hi:
                errors.append((path, f"must contain at most {hi} item(s)"))
            if unique:
                seen = set()
                for x in v:
                    key = json.dumps(x, sort_keys=True, default=str)
                    if key in seen:
                        errors.append((path, "items must be unique"))
                        break
                    seen.add(key)
            if item_v is None:
                return list(v) if isinstance(v, tuple) else v
            return [item_v(x, f"{path}[{i}]", errors) for i, x in enumerate(v)]

        return step

    def _object_step(self, schema, where, root):
        if not (root or any(k in schema for k in ("properties", "required", "additionalProperties"))):
            return None

        raw_props = schema.get("properties", {})
        if not isinstance(raw_props, dict):
            raise ToolSchemaError(f"{where}: 'properties' must be a dict")

        props, defaults = {}, {}
        for key, sub in raw_props.items():
            if not isinstance(key, str):
                raise ToolSchemaError(f"{where}: property names must be strings")
            props[key] = self.compile(sub, f"{where}.properties.{key}")
            if "default" in sub:
                defaults[key] = sub["default"]

        required = schema.get("required", [])
        if not isinstance(required, (list, tuple)) or not all(isinstance(r, str) for r in required):
            raise ToolSchemaError(f"{where}: 'required' must be a list of strings")
        required = tuple(dict.fromkeys(required))
        if raw_props or root:
            undeclared = [r for r in required if r not in props]
            if undeclared:
                raise ToolSchemaError(
                    f"{where}: required parameter(s) {undeclared} are not declared in 'properties'"
                )

        addl = schema.get("additionalProperties", False if root else True)
        addl_v = None
        if isinstance(addl, bool):
            allow_extra = addl
        elif isinstance(addl, dict):
            allow_extra = True
            addl_v = self.compile(addl, f"{where}.additionalProperties")
        else:
            raise ToolSchemaError(f"{where}: 'additionalProperties' must be a bool or a schema")

        # A default must satisfy its own schema, otherwise it is a bug in the tool definition.
        for key, d in defaults.items():
            errs = []
            props[key](copy.deepcopy(d), key, errs)
            if errs:
                raise ToolSchemaError(
                    f"{where}.properties.{key}: default {d!r} violates its own schema ({errs[0][1]})"
                )

        allowed_text = ", ".join(sorted(props)) or "none"

        def step(v, path, errors):
            out = {}
            unexpected = []
            for k, val in v.items():
                if not isinstance(k, str):
                    errors.append((path, f"parameter names must be strings, got {_short(k)}"))
                    continue
                child = f"{path}.{k}" if path else k
                pv = props.get(k)
                if pv is not None:
                    out[k] = pv(val, child, errors)
                elif addl_v is not None:
                    out[k] = addl_v(val, child, errors)
                elif allow_extra:
                    out[k] = val
                else:
                    unexpected.append(k)
            if unexpected:
                errors.append(
                    (path, f"unexpected parameter(s): {', '.join(sorted(unexpected))} "
                           f"(allowed: {allowed_text})")
                )
            for k, d in defaults.items():
                if k not in out and k not in v:
                    out[k] = copy.deepcopy(d) if isinstance(d, (dict, list)) else d
            missing = [r for r in required if r not in out]
            if missing:
                errors.append((path, f"missing required parameter(s): {', '.join(missing)}"))
            return out

        return step

    # -- value-set steps --------------------------------------------------- #

    @staticmethod
    def _const(expected):
        def step(v, path, errors):
            if not _same(v, expected):
                errors.append((path, f"must equal {expected!r}"))
            return v

        return step

    @staticmethod
    def _enum(values, where):
        if not isinstance(values, (list, tuple)) or not values:
            raise ToolSchemaError(f"{where}: 'enum' must be a non-empty list")
        vals = list(values)
        shown = ", ".join(repr(x) for x in vals)
        fast = frozenset(vals) if all(isinstance(x, str) for x in vals) else None

        def step(v, path, errors):
            if fast is not None:
                ok = isinstance(v, str) and v in fast
            else:
                ok = any(_same(v, e) for e in vals)
            if not ok:
                errors.append((path, f"must be one of: {shown}"))
            return v

        return step

    def _any_of(self, raw, where):
        if not isinstance(raw, list) or not raw:
            raise ToolSchemaError(f"{where}: 'anyOf' must be a non-empty list of schemas")
        branches = [self.compile(s, f"{where}.anyOf[{i}]") for i, s in enumerate(raw)]

        def step(v, path, errors):
            reasons = []
            for branch in branches:
                errs = []
                out = branch(v, path, errs)
                if not errs:
                    return out
                reasons.append(errs[0][1])
            errors.append((path, "does not match any allowed schema (" + "; ".join(reasons) + ")"))
            return v

        return step


def _check_signature(name, function, schema):
    """Fail at registration if the schema and the Python function cannot work together."""
    try:
        sig = inspect.signature(function)
    except (TypeError, ValueError):
        return  # builtins / C callables without introspection

    P = inspect.Parameter
    accepts_kwargs = any(p.kind is P.VAR_KEYWORD for p in sig.parameters.values())
    kw_names = {
        n for n, p in sig.parameters.items()
        if p.kind in (P.POSITIONAL_OR_KEYWORD, P.KEYWORD_ONLY)
    }
    props = schema.get("properties", {})
    required = set(schema.get("required", ()))

    if not accepts_kwargs:
        extra = sorted(set(props) - kw_names)
        if extra:
            raise ToolSchemaError(
                f"Tool '{name}': schema parameter(s) {extra} are not accepted by the function signature"
            )

    for pname, p in sig.parameters.items():
        if p.kind in (P.VAR_POSITIONAL, P.VAR_KEYWORD) or p.default is not P.empty:
            continue
        if p.kind is P.POSITIONAL_ONLY:
            raise ToolSchemaError(
                f"Tool '{name}': parameter '{pname}' is positional-only and cannot be passed by name"
            )
        guaranteed = pname in required or (
            isinstance(props.get(pname), dict) and "default" in props[pname]
        )
        if not guaranteed:
            raise ToolSchemaError(
                f"Tool '{name}': function requires '{pname}' but the schema neither requires it "
                f"nor gives it a default"
            )


# --------------------------------------------------------------------------- #
# Tool record + registry
# --------------------------------------------------------------------------- #

_TOOL_KEYS = ("name", "description", "parameters", "function", "requires_confirmation")

_ENUM_SYNONYMS = {
    "minimise": "minimize", "min": "minimize", "minimized": "minimize", "hide": "minimize",
    "maximise": "maximize", "max": "maximize", "maximized": "maximize", "fullscreen": "maximize",
    "full screen": "maximize", "bring to front": "focus", "activate": "focus", "switch": "focus",
    "show": "restore", "unminimize": "restore", "unminimise": "restore", "normal": "restore",
    "volumeup": "volume_up", "volume up": "volume_up", "volumedown": "volume_down", "volume down": "volume_down",
    "playpause": "play_pause", "play pause": "play_pause", "play": "play_pause", "pause": "play_pause",
    "next track": "next", "previous track": "previous", "prev": "previous",
}


def _match_enum(value, options):
    """Best-effort repair of a near-miss enum value; returns the value unchanged if nothing fits."""
    text = value.strip()
    by_fold = {str(o).casefold(): o for o in options}
    for candidate in (text.casefold(), text.casefold().replace(" ", "_"), text.casefold().replace("-", "_")):
        if candidate in by_fold:
            return by_fold[candidate]
    mapped = _ENUM_SYNONYMS.get(text.casefold())
    if mapped in options:
        return mapped
    close = difflib.get_close_matches(text.casefold(), list(by_fold), n=1, cutoff=0.75)
    return by_fold[close[0]] if close else value


# wrong-but-common argument names LLMs send -> candidate real names (first one the tool declares wins)
_ARG_ALIASES = {
    "id": ("hwnd", "pid", "trash_id", "batch_id", "reminder_id"),
    "window_id": ("hwnd",), "windowid": ("hwnd",), "handle": ("hwnd",), "window_handle": ("hwnd",),
    "window": ("hwnd", "title"), "window_title": ("title",), "name": ("title", "service_name", "target"),
    "app": ("process", "target"), "app_name": ("process", "target"), "application": ("process", "target"),
    "process_name": ("process",), "process_id": ("pid",),
    "file": ("path",), "file_path": ("path",), "filepath": ("path",), "filename": ("path", "filename"),
    "folder": ("path",), "directory": ("path",), "dir": ("path",),
    "src": ("source",), "from": ("source",), "dest": ("destination",), "to": ("destination",),
    "q": ("query",), "search": ("query",), "search_query": ("query",), "keyword": ("query",),
    "website": ("site",), "link": ("url",), "address": ("url",),
}


@dataclass(frozen=True)
class Tool:
    """Immutable tool record. Supports tool["name"] access like the old dict. Treat as read-only."""
    name: str
    description: str
    parameters: dict
    function: Callable[..., Any]
    requires_confirmation: bool
    _validate: Callable[[dict], dict] = field(repr=False, compare=False)

    def __getitem__(self, key):
        if key not in _TOOL_KEYS:
            raise KeyError(key)
        return getattr(self, key)

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default


async def _await(aw):
    return await aw


def _failure(exc):
    if isinstance(exc, ToolError):
        err = {"type": exc.code, "message": str(exc)}
        if isinstance(exc, ToolValidationError):
            err["details"] = exc.errors
        if isinstance(exc, ToolConfirmationRequired):
            err["tool"] = exc.tool
            err["arguments"] = exc.arguments
    else:
        err = {"type": ToolExecutionError.code, "message": f"{type(exc).__name__}: {exc}"}
    return {"ok": False, "error": err}


_EXPECTED_ERRORS = (OSError, ValueError, TimeoutError)  # includes FileNotFound / Permission errors


def _log_failure(name, exc):
    """Expected refusals are one clean line; only genuine bugs get a traceback."""
    if isinstance(exc, ToolConfirmationRequired):
        log.debug("tool '%s' is waiting for approval", name)  # normal flow, not an error
    elif isinstance(exc, (ToolError, *_EXPECTED_ERRORS)):
        log.warning("tool '%s' did not run: %s: %s", name, type(exc).__name__, exc)
    else:
        log.error("tool '%s' crashed", name, exc_info=exc)


class ToolRegistry:
    """
    Parameters
    ----------
    coerce : bool
        Convert near-misses from the LLM ("5" -> 5, "true" -> True, '["a"]' -> ["a"]).
        Off by default so behaviour stays strict like the original.
    check_signatures : bool
        Verify at registration that the function can actually accept the schema's parameters.
    confirm_callback : callable(name, arguments) -> bool, optional
        Asked when a tool requires confirmation and `confirmed` was not given.
        Approval only counts when it returns exactly True.
    """

    def __init__(self, *, coerce=False, check_signatures=True, confirm_callback=None):
        self._tools: dict = {}
        self._lock = threading.RLock()
        self._coerce = bool(coerce)
        self._check_signatures = bool(check_signatures)
        self._confirm_callback = confirm_callback
        self._describer = None      # (name, args) -> clean human sentence for the approval prompt
        self._resolver = None       # (name, args) -> args with friendly names pinned to exact targets

    # -- confirmation prompt / argument resolver hooks --------------------- #

    def set_confirmation_describer(self, fn):
        """fn(name, arguments) -> short plain-language question shown to the user for approval."""
        self._describer = fn

    def set_argument_resolver(self, fn):
        """
        fn(name, arguments) -> arguments. Runs after validation and BEFORE a human is asked, so
        a friendly reference ("the YouTube window") is pinned to one exact target, and an
        ambiguous or missing target goes back to the LLM instead of bothering the user.
        """
        self._resolver = fn

    def describe_confirmation(self, name, arguments):
        """Clean approval question for a tool call. Never raises and never exposes raw ids."""
        text = None
        if self._describer is not None:
            try:
                text = self._describer(name, dict(arguments or {}))
            except Exception:  # a describer bug must never block or garble the prompt
                log.exception("confirmation describer failed for %s", name)
        if not isinstance(text, str) or not text.strip():
            text = f"Allow Candy to {str(name).replace('_', ' ')}?"
        return " ".join(text.split())

    # -- registration ------------------------------------------------------ #

    def register(self, name, description, parameters, function, requires_confirmation=False):
        if name in self._tools:  # cheap early exit; re-checked under the lock below
            raise ToolRegistrationError(f"Tool already registered: {name}")

        if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
            raise ToolRegistrationError(
                f"Invalid tool name {name!r}: use 1-64 letters, digits, '_' or '-'"
            )
        if not isinstance(description, str) or not description.strip():
            raise ToolRegistrationError(f"Tool '{name}' needs a non-empty description")
        if not callable(function):
            raise ToolRegistrationError("Tool function must be callable")
        if not isinstance(parameters, dict):
            raise ToolRegistrationError("Parameters must be a dictionary")
        if parameters.get("type") != "object":
            raise ToolRegistrationError("Tool parameters must use object schema")
        if not isinstance(requires_confirmation, bool):
            raise ToolRegistrationError("requires_confirmation must be a bool")

        schema = copy.deepcopy(parameters)  # later mutation by the caller cannot affect us
        root = _Compiler(self._coerce).compile(schema, f"tool '{name}'", root=True)
        if self._check_signatures:
            _check_signature(name, function, schema)

        def validate(arguments):
            errors = []
            cleaned = root(arguments, "", errors)
            if errors:
                raise ToolValidationError(name, errors)
            return cleaned

        tool = Tool(name, description, schema, function, requires_confirmation, validate)
        with self._lock:
            if name in self._tools:
                raise ToolRegistrationError(f"Tool already registered: {name}")
            self._tools[name] = tool
        log.debug("registered tool %s (confirmation=%s)", name, requires_confirmation)

    def tool(self, parameters, *, name=None, description=None, requires_confirmation=False):
        """Decorator form of register(). Description defaults to the function's docstring."""
        def decorator(fn):
            self.register(
                name or fn.__name__,
                description or inspect.getdoc(fn) or "",
                parameters,
                fn,
                requires_confirmation,
            )
            return fn

        return decorator

    def unregister(self, name):
        with self._lock:
            return self._tools.pop(name, None) is not None

    # -- lookup ------------------------------------------------------------ #

    def get_tool(self, name):
        return self._tools.get(name) if isinstance(name, str) else None

    def names(self):
        return list(self._tools)

    def __contains__(self, name):
        return isinstance(name, str) and name in self._tools

    def __len__(self):
        return len(self._tools)

    def __iter__(self):
        return iter(self.names())

    def __repr__(self):
        return f"<ToolRegistry tools={self.names()}>"

    # -- schemas for the LLM ----------------------------------------------- #

    def get_available_tools(self):
        return [
            {
                "name": t.name,
                "description": t.description,
                "parameters": copy.deepcopy(t.parameters),
                "requires_confirmation": t.requires_confirmation,
            }
            for t in tuple(self._tools.values())
        ]

    def to_openai_tools(self):
        """OpenAI / Ollama / vLLM style `tools=` payload (no non-standard keys)."""
        return [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": copy.deepcopy(t.parameters),
                },
            }
            for t in tuple(self._tools.values())
        ]

    def to_anthropic_tools(self):
        """Anthropic Messages API style `tools=` payload."""
        return [
            {
                "name": t.name,
                "description": t.description,
                "input_schema": copy.deepcopy(t.parameters),
            }
            for t in tuple(self._tools.values())
        ]

    # -- execution --------------------------------------------------------- #

    def validate(self, name, arguments=None):
        """Validate (and normalise) arguments without running or confirming anything."""
        tool = self._lookup(name)
        return tool._validate(self._as_dict(name, arguments))

    def execute(self, name, arguments=None, confirmed=False):
        tool, args = self._prepare(name, arguments, confirmed)
        result = tool.function(**args)
        if inspect.isawaitable(result):
            result = self._run_awaitable(name, result)
        return result

    async def aexecute(self, name, arguments=None, confirmed=False):
        tool, args = self._prepare(name, arguments, confirmed)
        result = tool.function(**args)
        if inspect.isawaitable(result):
            result = await result
        return result

    def execute_safe(self, name, arguments=None, confirmed=False):
        """Never raises. Returns {"ok": True, "result": ...} or {"ok": False, "error": {...}}."""
        try:
            return {"ok": True, "result": self.execute(name, arguments, confirmed)}
        except Exception as exc:
            _log_failure(name, exc)
            return _failure(exc)

    async def aexecute_safe(self, name, arguments=None, confirmed=False):
        try:
            return {"ok": True, "result": await self.aexecute(name, arguments, confirmed)}
        except Exception as exc:
            _log_failure(name, exc)
            return _failure(exc)

    # -- internals --------------------------------------------------------- #

    def _lookup(self, name):
        tool = self._tools.get(name) if isinstance(name, str) else None
        if tool is None:
            hint = difflib.get_close_matches(str(name), list(self._tools), n=3)
            suffix = f" (did you mean: {', '.join(hint)}?)" if hint else ""
            raise ToolNotFoundError(f"Unknown tool: {name}{suffix}")
        return tool

    @staticmethod
    def _as_dict(name, arguments):
        if arguments is None:
            return {}
        if isinstance(arguments, str):
            text = arguments.strip()
            if not text:
                return {}
            try:
                arguments = json.loads(text)
            except ValueError as exc:
                raise ToolValidationError(name, [("", f"arguments are not valid JSON ({exc})")]) from None
        if not isinstance(arguments, dict):
            raise ToolValidationError(name, [("", "arguments must be a dictionary")])
        return arguments

    @staticmethod
    def _normalise_args(tool, args):
        """
        LLMs often send `id` / `window_id` / `file_path` instead of the schema's own name.
        Map the usual suspects onto the real parameter, and drop stray extras that the
        tool does not declare, rather than failing with "unexpected parameter(s): id".
        """
        props = (tool.parameters or {}).get("properties", {})
        if not props or not isinstance(args, dict):
            return args
        out = dict(args)
        for key in list(out):
            if key in props:
                continue
            target = next((t for t in _ARG_ALIASES.get(key.casefold(), ()) if t in props and t not in out), None)
            if target is not None:
                out[target] = out.pop(key)
        for key, value in list(out.items()):  # "minimise" / "Maximize " / "full screen" -> the schema's enum value
            spec = props.get(key)
            options = spec.get("enum") if isinstance(spec, dict) else None
            if options and isinstance(value, str) and value not in options:
                out[key] = _match_enum(value, options)
        extras = [k for k in out if k not in props]
        for key in extras:  # ignored on purpose: an undeclared extra never changes what the tool does
            log.debug("tool '%s': ignoring undeclared argument %r", tool.name, key)
            out.pop(key)
        return out

    def _prepare(self, name, arguments, confirmed):
        tool = self._lookup(name)
        raw = self._normalise_args(tool, self._as_dict(name, arguments))
        args = tool._validate(raw)  # validate BEFORE asking a human
        if self._resolver is not None:
            args = tool._validate(self._resolver(name, dict(args)))  # pin friendly targets, still pre-approval

        if tool.requires_confirmation and confirmed is not True:
            approved = (
                self._confirm_callback is not None
                and self._confirm_callback(name, args) is True
            )
            if not approved:
                exc = ToolConfirmationRequired(f"Confirmation required for tool: {name}")
                exc.tool, exc.arguments = name, args
                raise exc

        log.debug("executing tool %s", name)
        return tool, args

    @staticmethod
    def _run_awaitable(name, awaitable):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(_await(awaitable))  # no loop running: safe to drive it ourselves
        if hasattr(awaitable, "close"):
            awaitable.close()
        raise ToolExecutionError(
            f"Tool '{name}' is async and an event loop is already running; use 'await aexecute(...)'"
        )