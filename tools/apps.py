"""
Candy - application, browser and website discovery (tools/apps.py)

Why this exists
---------------
"open <app>" used to work only for programs registered under the Windows
"App Paths" registry key or sitting on PATH.  That misses most of what people
actually have installed: Microsoft Store apps and games, per-user installs
(Discord, Spotify, Telegram ...), Steam/Epic shortcuts, Office, etc.

This module builds an index of everything the OS itself lists as installed:

    1. Start Menu shortcuts (.lnk / .url)   - machine-wide and per-user
    2. Microsoft Store / UWP apps           - via the Start list (Get-StartApps)
    3. "App Paths" registry                 - chrome.exe, brave.exe, ...
    4. Add/Remove Programs registry         - apps with no Start Menu entry

It also resolves browser profiles ("my work account") from the browser's own
Local State file, and holds the catalogue of well-known websites that
`open_site` may open without asking for approval.

Nothing in here launches a process.  All launching and every safety check stays
in WindowsCapabilityLayer (tools/windows.py).
"""

from __future__ import annotations

import ctypes
import difflib
import json
import logging
import os
import re
import subprocess
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import quote, quote_plus

try:
    import winreg
except ImportError:  # keeps the module importable (and testable) off Windows
    winreg = None

try:
    import pythoncom
    import win32com.client as _win32com
except ImportError:
    pythoncom = _win32com = None

log = logging.getLogger("candy.apps")

__all__ = [
    "AppEntry", "AppIndex", "Match", "BROWSERS", "SITES", "AUMID_RE",
    "norm", "is_blocked_app_name", "browser_key", "find_browser_exe",
    "chromium_profiles", "match_profile", "mask_email", "default_browser_key",
    "build_site_url", "site_key", "start_menu_roots", "installed_browsers",
]

# ======================================================================
# TEXT NORMALISATION
# ======================================================================

# Words people add around an app name that never appear in the app's own name.
_NOISE_WORDS = frozenset({"app", "apps", "application", "program", "software", "game",
                          "desktop", "please", "exe", "the"})

# Everyday names -> the name the app is actually listed under.
_ALIASES = {
    "chrome": "google chrome", "gchrome": "google chrome",
    "edge": "microsoft edge", "msedge": "microsoft edge",
    "vscode": "visual studio code", "vs code": "visual studio code", "code": "visual studio code",
    "word": "word", "winword": "word", "excel": "excel", "ppt": "powerpoint",
    "powerpnt": "powerpoint", "teams": "microsoft teams", "calc": "calculator",
    "mspaint": "paint", "snip": "snipping tool", "vlc": "vlc media player",
    "obs": "obs studio", "store": "microsoft store", "whatsapp web": "whatsapp",
    "photoshop": "adobe photoshop", "premiere": "adobe premiere pro",
}

# Start-menu clutter that should never beat the real application.
_NOISE_ENTRY = re.compile(
    r"\b(uninstall|uninst|readme|read me|release notes|documentation|user guide|manual|"
    r"license|licence|changelog|web ?site|support|remove|repair|update)\b", re.I)

# Names (any word) that identify shells, interpreters and admin tools.  The layer
# also blocks by resolved .exe name; this catches Store apps / shortcuts where the
# executable is not visible.
_BLOCKED_NAME_TOKENS = frozenset({
    "powershell", "pwsh", "cmd", "prompt", "terminal", "regedit", "registry", "wsl",
    "bash", "shell", "python", "ubuntu", "debian", "kali", "opensuse", "scheduler",
    "services", "mmc", "msconfig", "diskpart",
})


def norm(text) -> str:
    text = str(text or "").casefold().replace("&", " and ").strip()
    text = re.sub(r"\.exe$", "", text)
    text = re.sub(r"[^0-9a-z\u00c0-\uffff]+", " ", text)
    return " ".join(text.split())


def _query_tokens(text: str) -> list[str]:
    tokens = norm(text).split()
    kept = [t for t in tokens if t not in _NOISE_WORDS]
    return kept or tokens


def is_blocked_app_name(name: str) -> bool:
    return any(t in _BLOCKED_NAME_TOKENS for t in norm(name).split())


# ======================================================================
# DATA
# ======================================================================

# Store / UWP "AppUserModelID":  <PackageFamilyName>!<AppId>
AUMID_RE = re.compile(r"[A-Za-z0-9][\w.\-]{0,127}_[a-z0-9]{13}![\w.\-]{1,64}")

# Custom URL schemes game launchers use in their Start Menu .url shortcuts.
_URL_SHORTCUT_SCHEMES = frozenset({
    "steam", "com.epicgames.launcher", "battlenet", "uplay", "origin2", "goggalaxy",
})

_SOURCE_PRIORITY = {"start_menu": 0, "store": 1, "app_paths": 2, "uninstall": 3}


@dataclass(frozen=True)
class AppEntry:
    name: str
    kind: str          # "exe" | "shortcut" | "uwp" | "url"
    target: str        # exe path | .lnk path | AppUserModelID | launcher URL
    source: str        # start_menu | store | app_paths | uninstall
    exe: str = ""      # resolved executable behind a shortcut ("" if unknown)
    noise: bool = False

    @property
    def key(self) -> str:
        """Identity used to de-duplicate the same app found through several sources."""
        ident = self.exe or (self.target if self.kind in {"exe", "uwp", "url"} else "")
        return (ident or f"{self.kind}:{self.target}").casefold()


@dataclass(frozen=True)
class Match:
    entry: AppEntry | None
    score: float
    alternatives: tuple[AppEntry, ...] = ()
    ambiguous: bool = False


# ======================================================================
# WINDOWS HELPERS (all defensive: a failing source just contributes nothing)
# ======================================================================

def _known_folder(guid: str) -> str | None:
    """SHGetKnownFolderPath for a KNOWNFOLDERID such as {7C5A40EF-...}."""
    if os.name != "nt":
        return None
    try:
        class _GUID(ctypes.Structure):
            _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                        ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]

        u = uuid.UUID(guid)
        g = _GUID(u.time_low, u.time_mid, u.time_hi_version, (ctypes.c_ubyte * 8)(*u.bytes[8:]))
        ptr = ctypes.c_void_p()
        shell32 = ctypes.windll.shell32
        shell32.SHGetKnownFolderPath.argtypes = [ctypes.c_void_p, ctypes.c_uint32,
                                                 ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        if shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(ptr)) != 0:
            return None
        try:
            return ctypes.wstring_at(ptr.value)
        finally:
            ctypes.windll.ole32.CoTaskMemFree(ptr)
    except Exception:  # noqa: BLE001
        return None


_APPID_PATH = re.compile(r"^\{([0-9A-Fa-f\-]{36})\}[\\/](.+)$")


def _appid_to_exe(appid: str) -> str:
    """Classic Start-list AppIDs look like '{KNOWNFOLDERGUID}\\Vendor\\app.exe' or a plain path."""
    appid = (appid or "").strip()
    m = _APPID_PATH.match(appid)
    if m:
        base = _known_folder("{" + m.group(1) + "}")
        if base:
            appid = os.path.join(base, m.group(2))
    appid = os.path.expandvars(appid)
    if appid.lower().endswith(".exe") and os.path.isabs(appid) and os.path.isfile(appid):
        return appid
    return ""


def start_menu_roots() -> list[str]:
    roots = []
    for var in ("ProgramData", "APPDATA"):
        base = os.environ.get(var)
        if base:
            roots.append(os.path.join(base, "Microsoft", "Windows", "Start Menu", "Programs"))
    return [r for r in roots if os.path.isdir(r)]


def _reg_subkeys(hive, path: str, view: int):
    if winreg is None:
        return
    try:
        with winreg.OpenKey(hive, path, 0, winreg.KEY_READ | view) as key:
            i = 0
            while True:
                try:
                    yield winreg.EnumKey(key, i)
                except OSError:
                    return
                i += 1
    except OSError:
        return


def _reg_values(hive, path: str, view: int, names: tuple[str, ...]) -> dict:
    out = {}
    if winreg is None:
        return out
    try:
        with winreg.OpenKey(hive, path, 0, winreg.KEY_READ | view) as key:
            for name in names:
                try:
                    out[name] = winreg.QueryValueEx(key, name)[0]
                except OSError:
                    pass
    except OSError:
        pass
    return out


def _reg_views():
    if winreg is None:
        return ()
    return (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY)


# ======================================================================
# COLLECTORS
# ======================================================================

def _scan_start_menu() -> list[AppEntry]:
    shortcuts: list[tuple[str, str]] = []   # (name, lnk path)
    entries: list[AppEntry] = []

    for root in start_menu_roots():
        base_depth = root.rstrip("\\/").count(os.sep)
        for folder, dirs, files in os.walk(root):
            if folder.count(os.sep) - base_depth >= 4:
                dirs[:] = []
            for filename in files:
                stem, ext = os.path.splitext(filename)
                ext = ext.casefold()
                full = os.path.join(folder, filename)
                if ext == ".lnk":
                    shortcuts.append((stem, full))
                elif ext == ".url":
                    url = _read_url_shortcut(full)
                    if url:
                        entries.append(AppEntry(stem, "url", url, "start_menu",
                                                noise=bool(_NOISE_ENTRY.search(stem))))

    targets = _resolve_lnk_targets([p for _, p in shortcuts])
    for stem, path in shortcuts:
        exe = targets.get(path, "")
        if exe and not exe.casefold().endswith(".exe"):
            continue  # shortcut to a folder / document / uninstall helper
        entries.append(AppEntry(stem, "shortcut", path, "start_menu", exe=exe,
                                noise=bool(_NOISE_ENTRY.search(stem))))
    return entries


def _read_url_shortcut(path: str) -> str:
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")[:4096]
    except OSError:
        return ""
    m = re.search(r"^URL=(\S+)", text, re.M)
    if not m:
        return ""
    url = m.group(1)
    scheme = url.split(":", 1)[0].casefold()
    return url if scheme in _URL_SHORTCUT_SCHEMES and len(url) <= 512 else ""


def _resolve_lnk_targets(paths: list[str]) -> dict[str, str]:
    """Resolve .lnk -> target exe through the Windows shell (COM).  Empty on failure."""
    if not paths or pythoncom is None or _win32com is None:
        return {}
    out: dict[str, str] = {}
    try:
        pythoncom.CoInitialize()
    except Exception:  # noqa: BLE001
        return {}
    try:
        shell = _win32com.Dispatch("WScript.Shell")
        for p in paths:
            try:
                target = shell.CreateShortCut(p).TargetPath
            except Exception:  # noqa: BLE001
                continue
            if target:
                out[p] = os.path.expandvars(target)
    except Exception:  # noqa: BLE001
        log.debug("COM shortcut resolution unavailable", exc_info=True)
    finally:
        try:
            pythoncom.CoUninitialize()
        except Exception:  # noqa: BLE001
            pass
    return out


def _scan_start_list() -> list[AppEntry]:
    """Everything the Start menu shows, including Microsoft Store apps and games."""
    if os.name != "nt":
        return []
    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    exe = os.path.join(system_root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    if not os.path.isfile(exe):
        return []
    script = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
              "Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress")
    try:
        proc = subprocess.run(
            [exe, "-NoProfile", "-NonInteractive", "-Command", script],
            shell=False, capture_output=True, timeout=40,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        data = json.loads(proc.stdout.decode("utf-8", "replace").strip() or "[]")
    except Exception:  # noqa: BLE001
        log.debug("Get-StartApps failed", exc_info=True)
        return []
    if isinstance(data, dict):
        data = [data]

    entries = []
    for item in data if isinstance(data, list) else []:
        name = str(item.get("Name") or "").strip()
        appid = str(item.get("AppID") or "").strip()
        if not name or not appid:
            continue
        noise = bool(_NOISE_ENTRY.search(name))
        if "!" in appid and AUMID_RE.fullmatch(appid):
            entries.append(AppEntry(name, "uwp", appid, "store", noise=noise))
        else:
            real = _appid_to_exe(appid)
            if real:
                entries.append(AppEntry(name, "exe", real, "start_menu", noise=noise))
    return entries


def _scan_app_paths() -> list[AppEntry]:
    if winreg is None:
        return []
    entries = []
    sub = r"Software\Microsoft\Windows\CurrentVersion\App Paths"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in _reg_views():
            for name in _reg_subkeys(hive, sub, view):
                if not name.casefold().endswith(".exe"):
                    continue
                value = _reg_values(hive, rf"{sub}\{name}", view, ("",)).get("")
                if not value:
                    continue
                path = os.path.expandvars(str(value).strip().strip('"'))
                if os.path.isabs(path) and os.path.isfile(path):
                    entries.append(AppEntry(name[:-4], "exe", path, "app_paths"))
    return entries


def _scan_uninstall() -> list[AppEntry]:
    if winreg is None:
        return []
    entries = []
    sub = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in _reg_views():
            for name in _reg_subkeys(hive, sub, view):
                v = _reg_values(hive, rf"{sub}\{name}", view,
                                ("DisplayName", "DisplayIcon", "SystemComponent"))
                title = str(v.get("DisplayName") or "").strip()
                icon = str(v.get("DisplayIcon") or "").strip()
                if not title or v.get("SystemComponent") == 1 or not icon:
                    continue
                icon = os.path.expandvars(icon.split(",")[0].strip().strip('"'))
                low = icon.casefold()
                if (low.endswith(".exe") and os.path.isabs(icon) and "unins" not in low
                        and "uninstall" not in low and os.path.isfile(icon)):
                    entries.append(AppEntry(title, "exe", icon, "uninstall"))
    return entries


def _collect_all() -> list[AppEntry]:
    found: list[AppEntry] = []
    for collector in (_scan_start_menu, _scan_start_list, _scan_app_paths, _scan_uninstall):
        try:
            found.extend(collector())
        except Exception:  # noqa: BLE001
            log.debug("app collector %s failed", collector.__name__, exc_info=True)
    return _dedupe(found)


def _dedupe(entries: list[AppEntry]) -> list[AppEntry]:
    """One entry per real app; prefer the source with the nicest name."""
    best: dict[str, AppEntry] = {}
    for e in sorted(entries, key=lambda e: _SOURCE_PRIORITY.get(e.source, 9)):
        best.setdefault(e.key, e)
    by_name: dict[tuple[str, str], AppEntry] = {}
    for e in best.values():
        by_name.setdefault((norm(e.name), e.kind), e)
    return sorted(by_name.values(), key=lambda e: norm(e.name))


# ======================================================================
# INDEX + MATCHING
# ======================================================================

def _score(q: str, q_tokens: list[str], entry: AppEntry) -> float:
    names = {norm(entry.name)}
    if entry.exe:
        names.add(norm(Path(entry.exe).stem))
    elif entry.kind == "exe":
        names.add(norm(Path(entry.target).stem))
    names.discard("")

    qc = q.replace(" ", "")
    qset = set(q_tokens)
    best = 0.0
    for n in names:
        if q == n:
            s = 100.0
        elif qc == n.replace(" ", ""):
            s = 97.0
        else:
            n_tokens = n.split()
            if qset and qset <= set(n_tokens):
                s = 90.0 - min(len(n_tokens) - len(qset), 5) * 2
            elif len(q) >= 3 and (n.startswith(q) or q.startswith(n) and len(n) >= 3):
                s = 80.0
            elif len(qc) >= 4 and qc in n.replace(" ", ""):
                s = 70.0
            else:
                ratio = difflib.SequenceMatcher(None, q, n).ratio()
                s = ratio * 75 if ratio >= 0.75 else 0.0
        best = max(best, s)
    if best and entry.noise:
        best -= 15
    return best


class AppIndex:
    """
    Thread-safe, cached index of installed applications.

    * Loads a cached copy instantly at start-up and refreshes it in the background
      when it is stale, so the first "open <app>" is not slow.
    * A lookup that misses triggers one (rate-limited) rescan, so an app installed
      a minute ago is still found.
    """

    MIN_SCORE = 60.0
    AMBIGUITY_GAP = 3.0

    def __init__(self, cache_path: Path | None = None, max_age: float = 6 * 3600,
                 collector: Callable[[], list[AppEntry]] | None = None,
                 rescan_cooldown: float = 60.0):
        self.cache_path = Path(cache_path) if cache_path else None
        self.max_age = max_age
        self.rescan_cooldown = rescan_cooldown
        self._collector = collector or _collect_all
        self._lock = threading.RLock()
        self._entries: list[AppEntry] = []
        self._built_at = 0.0
        self._scan_started = 0.0
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._load_cache()

    # ---- cache ----------------------------------------------------------

    def _load_cache(self) -> None:
        if not self.cache_path or not self.cache_path.is_file():
            return
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
            entries = [AppEntry(**e) for e in data["entries"]
                       if e.get("kind") in {"exe", "shortcut", "uwp", "url"}]
            self._entries, self._built_at = entries, float(data["built_at"])
            if entries:
                self._ready.set()
        except Exception:  # noqa: BLE001 - a corrupt cache just means a rescan
            log.debug("app cache unreadable", exc_info=True)

    def _save_cache(self) -> None:
        if not self.cache_path:
            return
        try:
            tmp = self.cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"built_at": self._built_at,
                                       "entries": [asdict(e) for e in self._entries]}),
                           encoding="utf-8")
            os.replace(tmp, self.cache_path)
        except OSError:
            log.debug("app cache not saved", exc_info=True)

    # ---- scanning -------------------------------------------------------

    def _scan(self) -> None:
        entries = self._collector()
        with self._lock:
            if entries:  # never replace a good index with an empty scan
                self._entries = entries
            self._built_at = time.time()
            self._save_cache()
        self._ready.set()

    def start_background_refresh(self, force: bool = False) -> None:
        with self._lock:
            fresh = self._entries and (time.time() - self._built_at) < self.max_age
            if (fresh and not force) or (self._thread and self._thread.is_alive()):
                return
            self._scan_started = time.monotonic()
            self._thread = threading.Thread(target=self._scan, name="candy-app-index", daemon=True)
            self._thread.start()

    def refresh(self) -> None:
        """Rescan now and wait for the result."""
        self.start_background_refresh(force=True)
        thread = self._thread
        if thread:
            thread.join(timeout=60)

    def entries(self) -> list[AppEntry]:
        if not self._ready.is_set():
            self.start_background_refresh(force=True)
            self._ready.wait(timeout=60)
        with self._lock:
            return list(self._entries)

    # ---- queries --------------------------------------------------------

    def _rank(self, query: str) -> list[tuple[float, AppEntry]]:
        q = norm(query)
        if not q:
            return []
        q_tokens = _query_tokens(query)
        q_clean = " ".join(q_tokens)
        variants = [(q_clean, q_tokens)]
        alias = _ALIASES.get(q_clean) or _ALIASES.get(q)
        if alias:
            variants.append((alias, alias.split()))

        scored = []
        for entry in self.entries():
            s = max(_score(v, t, entry) for v, t in variants)
            if s >= self.MIN_SCORE:
                scored.append((s, entry))
        scored.sort(key=lambda p: (-p[0], p[1].noise, len(p[1].name), p[1].name.casefold()))
        return scored

    def resolve(self, query: str, allow_rescan: bool = True) -> Match:
        ranked = self._rank(query)
        if not ranked and allow_rescan and time.monotonic() - self._scan_started > self.rescan_cooldown:
            self.refresh()  # maybe it was installed after the last scan
            ranked = self._rank(query)
        if not ranked:
            return Match(None, 0.0)

        best_score, best = ranked[0]
        rivals = tuple(e for s, e in ranked[1:6] if best_score - s <= self.AMBIGUITY_GAP)
        ambiguous = best_score < 100 and bool(rivals)
        return Match(best, best_score, rivals if ambiguous else tuple(e for _, e in ranked[1:4]), ambiguous)

    def search(self, query: str = "", limit: int = 40) -> list[AppEntry]:
        if not norm(query):
            return [e for e in self.entries() if not e.noise][:limit]
        return [e for _, e in self._rank(query)][:limit]

    def suggest(self, query: str, limit: int = 5) -> list[str]:
        """Closest names for a 'not found' message (looser than resolve)."""
        names = {norm(e.name): e.name for e in self.entries() if not e.noise}
        close = difflib.get_close_matches(norm(query), list(names), n=limit, cutoff=0.5)
        return [names[c] for c in close]

    @property
    def built_at(self) -> float:
        return self._built_at


# ======================================================================
# BROWSERS + PROFILES
# ======================================================================

@dataclass(frozen=True)
class BrowserSpec:
    key: str
    display: str
    exe: str
    chromium: bool            # supports --profile-directory
    user_data: str            # relative to %LOCALAPPDATA% (Local State lives here)
    install_paths: tuple[str, ...]   # "%VAR%\\relative" templates


_PF, _PF86, _LAD = "%ProgramFiles%", "%ProgramFiles(x86)%", "%LOCALAPPDATA%"

BROWSERS: dict[str, BrowserSpec] = {b.key: b for b in (
    BrowserSpec("chrome", "Google Chrome", "chrome.exe", True, r"Google\Chrome\User Data", (
        _PF + r"\Google\Chrome\Application\chrome.exe",
        _PF86 + r"\Google\Chrome\Application\chrome.exe",
        _LAD + r"\Google\Chrome\Application\chrome.exe")),
    BrowserSpec("brave", "Brave", "brave.exe", True, r"BraveSoftware\Brave-Browser\User Data", (
        _PF + r"\BraveSoftware\Brave-Browser\Application\brave.exe",
        _PF86 + r"\BraveSoftware\Brave-Browser\Application\brave.exe",
        _LAD + r"\BraveSoftware\Brave-Browser\Application\brave.exe")),
    BrowserSpec("edge", "Microsoft Edge", "msedge.exe", True, r"Microsoft\Edge\User Data", (
        _PF86 + r"\Microsoft\Edge\Application\msedge.exe",
        _PF + r"\Microsoft\Edge\Application\msedge.exe")),
    BrowserSpec("vivaldi", "Vivaldi", "vivaldi.exe", True, r"Vivaldi\User Data", (
        _LAD + r"\Vivaldi\Application\vivaldi.exe",
        _PF + r"\Vivaldi\Application\vivaldi.exe")),
    BrowserSpec("firefox", "Mozilla Firefox", "firefox.exe", False, "", (
        _PF + r"\Mozilla Firefox\firefox.exe",
        _PF86 + r"\Mozilla Firefox\firefox.exe")),
    BrowserSpec("opera", "Opera", "opera.exe", False, "", (
        _LAD + r"\Programs\Opera\opera.exe",
        _LAD + r"\Programs\Opera GX\opera.exe",
        _PF + r"\Opera\opera.exe")),
)}

_BROWSER_ALIASES = {
    "chrome": "chrome", "google chrome": "chrome", "googlechrome": "chrome",
    "brave": "brave", "brave browser": "brave",
    "edge": "edge", "msedge": "edge", "microsoft edge": "edge",
    "vivaldi": "vivaldi",
    "firefox": "firefox", "mozilla": "firefox", "mozilla firefox": "firefox",
    "opera": "opera", "opera gx": "opera",
}


def browser_key(name: str | None) -> str | None:
    return _BROWSER_ALIASES.get(norm(name)) if name else None


def find_browser_exe(key: str, app_paths_lookup: Callable[[str], Path] | None = None) -> Path | None:
    spec = BROWSERS[key]
    for template in spec.install_paths:
        path = Path(os.path.expandvars(template))
        if "%" not in str(path) and path.is_file():
            return path
    if app_paths_lookup:
        try:
            return app_paths_lookup(spec.exe)
        except (OSError, ValueError):
            return None
    return None


def installed_browsers(app_paths_lookup: Callable[[str], Path] | None = None) -> dict[str, Path]:
    return {k: p for k in BROWSERS if (p := find_browser_exe(k, app_paths_lookup))}


_DEFAULT_BROWSER_HINTS = (("brave", "brave"), ("chrome", "chrome"), ("msedge", "edge"),
                          ("edgehtm", "edge"), ("firefox", "firefox"), ("opera", "opera"),
                          ("vivaldi", "vivaldi"))


def default_browser_key() -> str | None:
    if winreg is None:
        return None
    try:
        with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice") as k:
            prog = str(winreg.QueryValueEx(k, "ProgId")[0]).casefold()
    except OSError:
        return None
    return next((key for hint, key in _DEFAULT_BROWSER_HINTS if hint in prog), None)


# ---- profiles ---------------------------------------------------------

_PROFILE_DIR = re.compile(r"^(Default|Profile \d{1,3}|Guest Profile)$")
_CONSUMER_DOMAINS = frozenset({"gmail.com", "googlemail.com", "outlook.com", "hotmail.com",
                               "live.com", "yahoo.com", "icloud.com", "proton.me",
                               "protonmail.com", "msn.com"})
_PROFILE_NOISE = frozenset({"account", "profile", "user", "my", "the", "browser", "one", "in", "on"})
_WORKISH = frozenset({"work", "office", "company", "business", "job", "corporate", "school",
                      "college", "university", "organization", "organisation"})
_PERSONALISH = frozenset({"personal", "private", "home", "own", "main"})


@dataclass(frozen=True)
class Profile:
    dir: str
    name: str
    gaia_name: str = ""
    email: str = ""

    @property
    def label(self) -> str:
        return self.name or self.gaia_name or self.dir


def mask_email(email: str) -> str:
    if "@" not in email:
        return ""
    user, domain = email.split("@", 1)
    return f"{user[:1]}***@{domain}"


def chromium_profiles(user_data: Path) -> list[Profile]:
    """Profiles of a Chromium browser, read from its Local State file."""
    state = Path(user_data) / "Local State"
    try:
        if state.stat().st_size > 8_000_000:
            return []
        cache = json.loads(state.read_text(encoding="utf-8"))["profile"]["info_cache"]
    except (OSError, ValueError, KeyError, TypeError):
        return []

    profiles = []
    for directory, info in (cache or {}).items():
        if not isinstance(info, dict) or not _PROFILE_DIR.match(str(directory)):
            continue  # Local State is user-writable: never trust a free-form directory name
        if not (Path(user_data) / directory).is_dir():
            continue
        profiles.append(Profile(directory, str(info.get("name") or "").strip(),
                                str(info.get("gaia_name") or "").strip(),
                                str(info.get("user_name") or "").strip()))

    def order(p: Profile):
        m = re.search(r"\d+", p.dir)
        return (p.dir != "Default", int(m.group()) if m else 0, p.dir)

    return sorted(profiles, key=order)


def match_profile(query: str, profiles: list[Profile]) -> tuple[Profile | None, str]:
    """Pick a profile from words like 'work', 'personal', 'Profile 2' or a name/e-mail."""
    if not profiles:
        return None, "No profiles were found for that browser."
    available = ", ".join(f"'{p.label}'" for p in profiles)
    for p in profiles:                                   # "Profile 2" / "Default" typed as-is
        if norm(query) == norm(p.dir):
            return p, ""
    q_tokens = [t for t in norm(query).split() if t not in _PROFILE_NOISE]
    if not q_tokens:
        return profiles[0], ""
    q = " ".join(q_tokens)
    if q.isdigit():                                      # "profile 2" -> Profile 2
        for p in profiles:
            if norm(p.dir) == f"profile {q}":
                return p, ""

    def haystack(p: Profile) -> list[str]:
        local, _, domain = p.email.partition("@")
        company = norm(domain.rsplit(".", 1)[0]) if domain and domain.casefold() not in _CONSUMER_DOMAINS else ""
        return [norm(p.name), norm(p.gaia_name), norm(local), norm(p.dir), company]

    for p in profiles:                                   # exact
        if q in haystack(p) or q == norm(p.email):
            return p, ""
    hits = [p for p in profiles if all(any(t in h.split() for h in haystack(p)) for t in q_tokens)]
    if len(hits) == 1:
        return hits[0], ""
    hits = [p for p in profiles if any(len(q) >= 3 and q in h for h in haystack(p))]
    if len(hits) == 1:
        return hits[0], ""

    # "work account": the one profile signed in with a non-consumer (company) e-mail
    def corporate(p: Profile) -> bool:
        return "@" in p.email and p.email.split("@", 1)[1].casefold() not in _CONSUMER_DOMAINS

    if set(q_tokens) & _WORKISH:
        pool = [p for p in profiles if corporate(p)]
        if len(pool) == 1:
            return pool[0], ""
    if set(q_tokens) & _PERSONALISH:
        pool = [p for p in profiles if "@" in p.email and not corporate(p)]
        if len(pool) == 1:
            return pool[0], ""

    if len(hits) > 1:
        return None, f"'{query}' matches several profiles ({available}). Ask which one."
    return None, f"No profile matches '{query}'. Available profiles: {available}."


# ======================================================================
# WEBSITE CATALOGUE  (fixed hosts -> safe to open without approval)
# ======================================================================

# key -> (home URL, search URL template with {q} or None)
SITES: dict[str, tuple[str, str | None]] = {
    "google": ("https://www.google.com/", "https://www.google.com/search?q={q}"),
    "youtube": ("https://www.youtube.com/", "https://www.youtube.com/results?search_query={q}"),
    "youtube_music": ("https://music.youtube.com/", "https://music.youtube.com/search?q={q}"),
    "gmail": ("https://mail.google.com/", None),
    "google_drive": ("https://drive.google.com/", "https://drive.google.com/drive/search?q={q}"),
    "google_maps": ("https://www.google.com/maps", "https://www.google.com/maps/search/{q}"),
    "google_calendar": ("https://calendar.google.com/", None),
    "google_translate": ("https://translate.google.com/", None),
    "bing": ("https://www.bing.com/", "https://www.bing.com/search?q={q}"),
    "duckduckgo": ("https://duckduckgo.com/", "https://duckduckgo.com/?q={q}"),
    "wikipedia": ("https://en.wikipedia.org/", "https://en.wikipedia.org/w/index.php?search={q}"),
    "github": ("https://github.com/", "https://github.com/search?q={q}"),
    "stackoverflow": ("https://stackoverflow.com/", "https://stackoverflow.com/search?q={q}"),
    "reddit": ("https://www.reddit.com/", "https://www.reddit.com/search/?q={q}"),
    "linkedin": ("https://www.linkedin.com/", "https://www.linkedin.com/search/results/all/?keywords={q}"),
    "x": ("https://x.com/", "https://x.com/search?q={q}"),
    "whatsapp_web": ("https://web.whatsapp.com/", None),
    "netflix": ("https://www.netflix.com/", "https://www.netflix.com/search?q={q}"),
    "spotify": ("https://open.spotify.com/", "https://open.spotify.com/search/{q}"),
}

_SITE_ALIASES = {
    "yt": "youtube", "you tube": "youtube", "ytmusic": "youtube_music", "maps": "google_maps",
    "drive": "google_drive", "gdrive": "google_drive", "calendar": "google_calendar",
    "translate": "google_translate", "ddg": "duckduckgo", "wiki": "wikipedia",
    "so": "stackoverflow", "twitter": "x", "whatsapp": "whatsapp_web",
    "mail": "gmail", "email": "gmail",
}

_YOUTUBE_SORT = {"latest": "CAI="}   # YouTube's "Upload date" sort


def site_key(site: str) -> str:
    """Canonical key for a site name or alias. Raises ValueError for unknown sites."""
    key = norm(site).replace(" ", "_")
    key = _SITE_ALIASES.get(norm(site), _SITE_ALIASES.get(key, key))
    if key not in SITES:
        raise ValueError(f"Unknown site '{site}'. Known sites: {', '.join(sorted(SITES))}.")
    return key


def build_site_url(site: str, query: str | None = None, sort: str | None = None) -> tuple[str, bool]:
    """Return (url, sort_applied).  Raises ValueError for unknown sites."""
    key = norm(site).replace(" ", "_")
    key = _SITE_ALIASES.get(norm(site), _SITE_ALIASES.get(key, key))
    if key not in SITES:
        raise ValueError(f"Unknown site '{site}'. Known sites: {', '.join(sorted(SITES))}. "
                         "For anything else use open_url.")
    home, template = SITES[key]
    query = (query or "").strip()
    if not query:
        return home, False
    if template is None:
        raise ValueError(f"{key} has no search; call open_site without a query.")
    prefix = template.split("{q}")[0]
    encoded = quote_plus(query, safe="") if "?" in prefix else quote(query, safe="")
    url = template.format(q=encoded)
    applied = False
    if key == "youtube" and sort in _YOUTUBE_SORT:
        url += "&sp=" + quote(_YOUTUBE_SORT[sort], safe="")
        applied = True
    return url, applied