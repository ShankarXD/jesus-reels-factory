"""Decides what comes next. Pure functions, so every rule is testable."""
import json
import random
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Decision:
    action: str                 # standalone | continue | new_series
    story_id: str | None = None
    reason: str = ""


def decide(position: int, pattern: list[str], active: list[dict], *, max_active: int, max_parts_per_day: int, force: str | None = None) -> Decision:
    """`active` rows: id, planned_parts, last_number, last_status, parts_today, oldest first.
    A series can continue only when its previous part is fully rendered."""
    slot = force or pattern[position % len(pattern)]
    if slot == "standalone":
        return Decision("standalone", reason="standalone slot")
    open_ = [s for s in active if s["last_number"] < s["planned_parts"] and (s["last_number"] == 0 or s["last_status"] == "rendered")]
    fresh = [s for s in open_ if s["parts_today"] < max_parts_per_day]
    if fresh:                    # finish what is furthest along before anything else
        s = max(fresh, key=lambda s: s["last_number"] / s["planned_parts"])
        return Decision("continue", s["id"], f"part {s['last_number'] + 1} of {s['planned_parts']}")
    if len(active) < max_active:
        return Decision("new_series", reason="room for another series")
    if open_:
        s = min(open_, key=lambda s: s["parts_today"])
        return Decision("continue", s["id"], "every series had its turn today")
    return Decision("standalone", reason="all active series are blocked by a failed part")


def pick(options: list, used: list, rng: random.Random, weights: dict | None = None):
    """Random choice among options not used recently. Recent = the last half of the list's length."""
    cooling = set(list(dict.fromkeys(u for u in used if u))[: len(options) // 2])
    pool = [o for o in options if o not in cooling] or list(options)
    return rng.choices(pool, [(weights or {}).get(o, 1.0) for o in pool])[0]


def load_bank(folder: Path) -> dict[str, list[dict]]:
    """config/bank/*.jsonl -> {"standalone_family": [...], "series_secrets": [...], "passages": [...]}"""
    return {f.stem: [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()] for f in sorted(folder.glob("*.jsonl"))}


def _from_seed(s: dict, category: str) -> dict:
    return {"category": category, "seed_id": s["id"], "theme": s["theme"], "protagonist": s["who"], "setting": s["where"], "problem": s["problem"],
            "twist": s["turn"], "jesus_as": s["jesus_as"], "tone": s["tone"], "shape": s["problem"], "parts": s.get("parts"), "cliffhangers": s.get("cliffhangers", []), **{k: s.get(k, "") for k in ("hook", "clock", "escalation")}}


def choose_idea(kind: str, matrix: dict, bank: dict, used: set[str], recent: list[dict], standalone_n: int, categories: list[str], rng: random.Random,
                weights: dict | None = None) -> dict:
    """Every idea in the bank is used exactly once. Only when the whole bank is empty are new combinations mixed from the matrix."""
    category = "series" if kind == "series" else categories[standalone_n % len(categories)]
    if category == "gospel":
        if fresh := [p for p in bank.get("passages", []) if p["id"] not in used]:
            p = rng.choice(fresh)
            return {"category": "gospel", "seed_id": p["id"], "title": p["title"], "scripture_ref": p["ref"], "theme": "gospel", "protagonist": p["listener"],
                    "angle": p["angle"], "setting": "", "twist": ""}
        category = rng.choice([c for c in categories if c != "gospel"])
    prefix = "series_" if kind == "series" else "standalone_"
    left = {k[len(prefix):]: [s for s in v if s["id"] not in used] for k, v in bank.items() if k.startswith(prefix)}
    left = {k: v for k, v in left.items() if v}
    if left:
        if kind == "series":                      # the drawer used longest ago, so mysteries, journeys and friendships take turns
            last = [r["category"] for r in recent if r["kind"] == "series"]
            name = min(left, key=lambda k: -last.index(f"series:{k}") if f"series:{k}" in last else -999)
        elif category in left:
            w = (weights or {}).get("category", {}).get(category, 1.0)      # a weak drawer sometimes gives its turn to a stronger one
            name = category if rng.random() < w else rng.choices(list(left), [(weights or {}).get("category", {}).get(k, 1.0) for k in left])[0]
        else:
            name = max(left, key=lambda k: len(left[k]))
        tones = [r["plan"].get("tone") if isinstance(r.get("plan"), dict) else None for r in recent[:1]]
        pool = [s for s in left[name] if s["tone"] not in tones] or left[name]
        return _from_seed(rng.choice(pool), f"series:{name}" if kind == "series" else name)

    def col(c):
        return [r[c] for r in recent]
    w = weights or {}
    return {"category": category, "theme": pick(matrix["themes"], col("theme"), rng, w.get("theme")), "setting": pick(matrix["settings"], col("setting"), rng),
            "protagonist": pick(matrix["protagonists"], col("protagonist"), rng), "twist": pick(matrix["twists"], col("twist"), rng),
            "shape": rng.choice(matrix["series_shapes"]), "tone": rng.choice(["tense", "tense", "surprising", "bittersweet", "tender"])}


def choose_look(looks: dict, recent: list[dict], rng: random.Random) -> dict:
    """A new combination of art style, Jesus design and captions, always different from the last few stories."""
    old = [r.get("look") or {} for r in recent]
    style = pick(list(looks["art_styles"]), [x.get("style") for x in old], rng)
    jesus = pick(list(looks["jesus"]), [x.get("jesus") for x in old], rng)
    fonts = [c["font"] for c in looks["captions"]]
    return {"style": style, "jesus": jesus, "font": pick(fonts, [x.get("font") for x in old], rng), "voice": rng.randrange(1000)}
