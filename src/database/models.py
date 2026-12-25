"""Small typed records shared between modules, and the database connection helper."""
import time
from dataclasses import dataclass, field
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from ..errors import AuthError, TransientError


@dataclass
class SceneTiming:
    start: float
    duration: float          # until the next scene starts (transitions overlap past this point)


@dataclass
class Word:
    text: str
    start: float
    end: float
    line: int                # running number of the spoken line it belongs to
    speaker: str


@dataclass
class Timeline:
    scenes: list[SceneTiming]
    words: list[Word]
    voice_wav: Path          # 48 kHz mono, full length of the video
    duration: float
    provider: str = ""
    extra: dict = field(default_factory=dict)


class Db:
    """Short-lived connections: renders take minutes and Supabase's pooler drops idle sessions."""

    def __init__(self, dsn: str):
        self.dsn = dsn

    def connect(self):
        for wait in (2, 5, None):                      # a short network hiccup must not cost a whole render
            try:
                return psycopg.connect(self.dsn, row_factory=dict_row, prepare_threshold=None, connect_timeout=20)
            except psycopg.OperationalError as e:
                if wait is None or "password" in str(e):
                    raise TransientError("database connection failed. Check DATABASE_URL (use Supabase's transaction pooler address).") from None
                time.sleep(wait)
            except (psycopg.Error, ValueError):       # the driver's own message quotes the address with the password: never show it
                raise AuthError("DATABASE_URL is not a valid address. Characters like @ / # % in the password must be URL-encoded.") from None

    def q(self, sql: str, *params) -> list[dict]:
        with self.connect() as c:
            cur = c.execute(sql, params)
            return cur.fetchall() if cur.description else []

    def one(self, sql: str, *params) -> dict | None:
        rows = self.q(sql, *params)
        return rows[0] if rows else None


__all__ = ["Db", "Jsonb", "SceneTiming", "Timeline", "Word"]
