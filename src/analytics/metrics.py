"""Daily snapshot of how recent Reels perform. Metrics Meta no longer offers are simply absent."""
import time
from datetime import UTC, datetime, timedelta

from ..errors import AuthError, FactoryError, PublishingBlocked, QuotaError

NAMES = ["blue_reels_play_count", "fb_reels_total_plays", "fb_reels_replay_count", "post_total_media_view_unique", "post_impressions_unique",
         "post_video_avg_time_watched", "post_video_view_time", "post_video_retention_graph", "post_video_social_actions",
         "post_video_likes_by_reaction_type", "post_video_followers"]


def _num(v) -> int:
    return int(sum(x for x in v.values() if isinstance(x, (int, float)))) if isinstance(v, dict) else int(v or 0) if isinstance(v, (int, float)) else 0


def _part(v, word) -> int:
    return int(sum(n for k, n in v.items() if word in k.lower() and isinstance(n, (int, float)))) if isinstance(v, dict) else 0


def collect(repo, cfg, meta, now=None, seconds=600) -> dict:
    now, saved, note = now or datetime.now(UTC), 0, ""
    end = time.monotonic() + seconds
    for r in repo.published_since(now - timedelta(days=14), now.date()):      # once a day per Reel: these are many requests
        if time.monotonic() > end:
            note = "time limit, the rest follows in the next run"
            break
        try:
            m = meta.insights(r["fb_video_id"], NAMES)
        except (AuthError, QuotaError, PublishingBlocked) as e:      # no read_insights, or Meta wants a pause: publishing matters more
            note = str(e)
            break
        except FactoryError as e:
            note = str(e)
            continue
        if not m:
            continue
        m["reach"] = m.get("post_total_media_view_unique", m.get("post_impressions_unique"))
        social = m.get("post_video_social_actions")
        repo.save_metrics(r["episode_id"], now.date(), m, _num(m.get("blue_reels_play_count") or m.get("fb_reels_total_plays")),
                          _num(m.get("post_video_avg_time_watched")), _part(social, "share"), _part(social, "comment"),
                          _num(m.get("post_video_likes_by_reaction_type")))
        saved += 1
    return {"saved": saved, "note": note}
