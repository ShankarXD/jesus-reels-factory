import hashlib
import re
from pathlib import Path

STOP = set("a an the and or of to in on at for with his her their he she they it is was who that this from by as but not be".split())


def tokens(t: str) -> set[str]:
    return {re.sub(r"(ing|ed|s)$", "", w) for w in re.findall(r"[a-z']{3,}", t.lower()) if w not in STOP}


def similarity(a: str, b: str) -> float:
    x, y = tokens(a), tokens(b)
    return len(x & y) / len(x | y) if x and y else 0.0


def too_similar(text: str, others, limit=0.55) -> str | None:
    return next((o for o in others if similarity(text, o) >= limit), None)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()
