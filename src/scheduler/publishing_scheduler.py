"""Decides whether a Reel is due right now. Pure logic: no clock, database or network of its own."""
import random
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo


def _time(v) -> time:
    return v if isinstance(v, time) else time(*map(int, str(v).split(":")[:2]))


def allowance(cfg, local_day, first_local_day) -> int:
    """Reels allowed on this day, honouring the warm-up plan of a new Page."""
    target, warm = cfg["publishing.daily_target"], cfg["publishing.warmup"] or []
    day = (local_day - first_local_day).days if first_local_day else 0
    return min(target, warm[day]) if day < len(warm) else target


def spread(slots: list[time], n: int) -> list[time]:
    """Pick n slots spaced evenly across the day."""
    if n >= len(slots):
        return slots
    if n <= 1:
        return slots[len(slots) // 2:][:max(n, 0)]
    return [slots[round(i * (len(slots) - 1) / (n - 1))] for i in range(n)]


MIN_LEAD = timedelta(minutes=12)      # Meta asks for at least 10 minutes on Page posts; the upload itself takes a moment


def _at(day, slot: time, tz) -> datetime:
    """Exact moment of a local slot, in UTC, so daylight saving changes are handled by the calendar."""
    return datetime.combine(day, slot, tz).astimezone(UTC)


def day_slots(cfg, day, first_local_day, slots=None) -> list[datetime]:
    tz = ZoneInfo(cfg["publishing.timezone"])
    return [_at(day, s, tz) for s in spread(sorted(_time(s) for s in (slots or cfg["publishing.slots"])), allowance(cfg, day, first_local_day))]


def plan(now_utc: datetime, cfg, published_times_utc: list, first_published_at, slots=None, native=True, rng=random) -> tuple:
    """(True, why, None): publish now. (True, why, time): hand it to Facebook for that time. (False, why, None): nothing to do."""
    ok, why = decide(now_utc, cfg, published_times_utc, first_published_at, slots)
    if ok or not native:
        return ok, why, None
    p, tz = "publishing.", ZoneInfo(cfg["publishing.timezone"])
    first, today = first_published_at.astimezone(tz).date() if first_published_at else None, now_utc.astimezone(tz).date()
    for day in (today, today + timedelta(days=1)):
        done = sum(t.astimezone(tz).date() == day for t in published_times_utc)
        for slot in day_slots(cfg, day, first, slots)[done:]:
            if slot - now_utc > timedelta(minutes=cfg[p + "lead_minutes"]):
                return False, why, None
            if slot - now_utc < MIN_LEAD:                 # passed or too close: decide() posts it directly
                return False, why, None
            when = slot + timedelta(seconds=round(rng.uniform(0, cfg[p + "jitter_minutes"]) * 60))
            if published_times_utc and when - max(published_times_utc) < timedelta(minutes=cfg[p + "min_gap_minutes"]):
                return False, why, None
            if sum(t > when - timedelta(hours=24) for t in published_times_utc) >= cfg[p + "rolling_24h_cap"]:
                return False, "the rolling 24-hour limit is reached", None
            return True, f"planned for {when.astimezone(tz):%H:%M} {cfg[p + 'timezone']}", when
    return False, why, None


def decide(now_utc: datetime, cfg, published_times_utc: list, first_published_at, slots=None) -> tuple[bool, str]:
    """GitHub's cron is often late or skipped, so any slot missed earlier today is still owed until midnight."""
    p = "publishing."
    if sum(t > now_utc - timedelta(hours=24) for t in published_times_utc) >= cfg[p + "rolling_24h_cap"]:
        return False, "the rolling 24-hour limit is reached"
    tz = ZoneInfo(cfg[p + "timezone"])
    now = now_utc.astimezone(tz)
    target = allowance(cfg, now.date(), first_published_at.astimezone(tz).date() if first_published_at else None)
    done = sum(t.astimezone(tz).date() == now.date() for t in published_times_utc)
    if done >= target:
        return False, f"today's target of {target} is reached"
    todays = spread(sorted(_time(s) for s in (slots or cfg[p + "slots"])), target)
    due = sum(_at(now.date(), s, tz) <= now_utc for s in todays)
    if done >= due:
        nxt = next((s for s in todays[done:] if _at(now.date(), s, tz) > now_utc), None)
        return False, f"next slot is {nxt:%H:%M} {cfg[p + 'timezone']}" if nxt else "no more slots today"
    if published_times_utc:
        gap = now_utc - max(published_times_utc)
        if gap < timedelta(minutes=cfg[p + "min_gap_minutes"]):
            return False, f"only {int(gap.total_seconds() // 60)} minutes since the last Reel"
    return True, f"slot due ({done + 1} of {target} today)"
