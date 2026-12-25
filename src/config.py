"""Settings from config/*.yaml, secrets from the environment only."""
import logging
import os
import re
from functools import cached_property
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SECRET_NAMES = ("GEMINI_API_KEY", "ANTHROPIC_API_KEY", "CLOUDFLARE_API_TOKEN", "FAL_KEY", "ELEVENLABS_API_KEY",
                "META_PAGE_ACCESS_TOKEN", "SUPABASE_SERVICE_ROLE_KEY", "TELEGRAM_BOT_TOKEN", "DATABASE_URL")


def redact(text: str) -> str:
    text = str(text)
    for n in SECRET_NAMES:
        v = os.environ.get(n)
        if v and len(v) > 5:
            text = text.replace(v, "***")
    pw = re.match(r"[^:]+://[^:]*:(.+)@", os.environ.get("DATABASE_URL", "").strip())      # drivers quote parts of a mistyped address
    if pw and len(pw[1]) > 5:
        text = text.replace(pw[1], "***")
    text = re.sub(r"(postgres(?:ql)?://[^:\s]+:)[^@\s]+@", r"\1***@", text)
    text = re.sub(r"(access_token=|token=|/bot)[A-Za-z0-9:_\-.%]{12,}", r"\1***", text)
    return text


class _Redactor(logging.Formatter):
    def format(self, record):
        return redact(super().format(record))


def setup_logging():
    h = logging.StreamHandler()
    h.setFormatter(_Redactor("%(asctime)s %(levelname)s %(name)s: %(message)s", "%H:%M:%S"))
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), handlers=[h], force=True)
    for n in ("httpx", "httpcore", "phonemizer"):   # httpx logs full URLs, including signed ones
        logging.getLogger(n).setLevel(logging.WARNING)


class Config:
    def __init__(self, overrides: dict | None = None, directory: Path = ROOT / "config"):
        self.data = yaml.safe_load((directory / "settings.yaml").read_text())
        self.matrix = yaml.safe_load((directory / "story_matrix.yaml").read_text())
        self.style = yaml.safe_load((directory / "visual_style.yaml").read_text())
        self.looks = yaml.safe_load((directory / "looks.yaml").read_text())
        self.directory = directory
        for k, v in (overrides or {}).items():
            self.set(k, v)

    def set(self, dotted: str, value):
        d = self.data
        *path, last = dotted.split(".")
        for p in path:
            d = d.setdefault(p, {})
        d[last] = value

    def __getitem__(self, dotted: str):
        d = self.data
        for p in dotted.split("."):
            d = d[p]
        return d

    @staticmethod
    def env(name: str, required=False, default="") -> str:
        v = os.environ.get(name, "").strip() or default
        if required and not v:
            from .errors import AuthError
            raise AuthError(f"{name} is not set. Add it under GitHub > Settings > Secrets and variables > Actions.")
        return v

    @cached_property
    def bank(self) -> dict:
        from .scheduler.rotation_engine import load_bank
        return load_bank(self.directory / "bank")

    def style_for(self, look: dict | None) -> dict:
        """Drawing instructions for one story."""
        name = (look or {}).get("style")
        return {**self.style, "style": self.looks["art_styles"].get(name, self.style["style"])}

    def caption_style(self, look: dict | None) -> dict:
        return next((c for c in self.looks["captions"] if c["font"] == (look or {}).get("font")), self.looks["captions"][0])

    @cached_property
    def work_dir(self) -> Path:
        p = Path(self.env("WORK_DIR", default=str(ROOT / ".work")))
        p.mkdir(parents=True, exist_ok=True)
        return p

    @cached_property
    def model_dir(self) -> Path:
        return Path(self.env("MODEL_DIR", default=str(ROOT / ".models")))
