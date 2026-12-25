"""Turns results into gentle preferences. Weights stay within 0.7-1.4, so no theme ever disappears or takes over."""
from collections import defaultdict
from math import log1p
from statistics import mean, median

LOW, HIGH, MIN_SAMPLES, MIN_PLAYS = 0.7, 1.4, 5, 20


def _ratio(v, base):
    return min(2.0, max(0.5, v / base)) if base > 0 else 1.0


def weights(repo) -> dict:
    rows = [r for r in repo.performance_rows() if r["plays"] >= MIN_PLAYS and r["duration"]]
    out = {"theme": {}, "category": {}}
    if len(rows) < MIN_SAMPLES:
        return out
    for r in rows:
        r["watch"], r["share"], r["reach"] = r["avg_watch_ms"] / 1000 / r["duration"], r["shares"] / r["plays"], log1p(r["plays"])
    base = {k: median(r[k] for r in rows) for k in ("watch", "reach")} | {"share": mean(r["share"] for r in rows)}
    for r in rows:                                   # finishing the story and sharing it count for more than raw views
        r["score"] = 0.5 * _ratio(r["watch"], base["watch"]) + 0.3 * _ratio(r["share"], base["share"]) + 0.2 * _ratio(r["reach"], base["reach"])
    avg = mean(r["score"] for r in rows)
    for dim in out:
        groups = defaultdict(list)
        for r in rows:
            groups[r[dim]].append(r["score"])
        for name, s in groups.items():
            n = len(s)
            w = 1 + (mean(s) / avg - 1) * n / (n + 5) if n >= MIN_SAMPLES else 1.0
            out[dim][name] = round(min(HIGH, max(LOW, w)), 3)
    return out
