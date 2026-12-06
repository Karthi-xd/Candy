"""Your choices (voice, speed, devices), saved between runs in data/settings.json."""
import json
import logging
import os
from dataclasses import asdict, dataclass, fields

from . import config

logger = logging.getLogger(__name__)


@dataclass
class Settings:
    engine: str = "piper"            # "piper" or "kokoro"
    voice: str = config.DEFAULT_PIPER_VOICE
    speaker: int | None = None       # for multi-speaker Piper voices
    speed: float = 1.0
    speak_replies: bool = True
    input_device: int | str | None = None
    output_device: int | str | None = None

    @classmethod
    def load(cls, path=None) -> "Settings":
        path = path or config.SETTINGS
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return cls()
        except (OSError, ValueError):
            logger.warning("Could not read %s; using defaults", path)
            return cls()
        known = {f.name for f in fields(cls)}
        settings = cls(**{k: v for k, v in raw.items() if k in known})
        settings.speed = min(1.6, max(0.6, float(settings.speed or 1.0)))
        return settings

    def save(self, path=None) -> None:
        path = path or config.SETTINGS
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_suffix(".tmp")
        part.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
        os.replace(part, path)  # never leave a half-written file under the real name