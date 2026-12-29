"""Publishing against a real Postgres and a fake Graph API that behaves like Meta, including its failures."""
import hashlib
import json
import threading
from datetime import UTC, datetime, timedelta

import httpx
import psycopg
import pytest

from src.analytics import metrics, performance_analyzer
from src.config import Config
from src.database.models import Db, Jsonb
from src.database.publishing_repo import PublishingRepo
from src.errors import AuthError, PublishingBlocked, QuotaError
from src.http import Http
from src.notifications.telegram import Notifier
from src.publishing.meta_client import MetaClient
from src.publishing.publisher import Publisher, cleanup
from src.scheduler.publishing_scheduler import day_slots, decide, plan

TIMES = {"publishing.slots": ["07:00", "10:00", "12:30", "15:30", "18:30", "21:00"], "publishing.daily_target": 6, "publishing.min_gap_minutes": 70}   # the rules are tested on a fixed timetable, whatever settings.yaml says

NOON = datetime(2026, 12, 28, 17, 0, tzinfo=UTC)          # 12:00 in New York: two slots have passed
TOKEN = "EAAB-secret-page-token"


class Repo(PublishingRepo, Db):
    def get_setting(self, key, default=None):
        r = self.one("select value from settings where key=%s", key)
        return r["value"] if r else default

    def set_setting(self, key, value):
        self.q("insert into settings(key,value) values(%s,%s) on conflict(key) do update set value=excluded.value", key, Jsonb(value))


class Graph:
    """Stateful stand-in for graph.facebook.com and rupload.facebook.com."""

    def __init__(self):
        self.videos, self.calls, self.fail, self.auto_publish, self.clock = {}, [], {}, True, lambda: NOON

    def __call__(self, req: httpx.Request):
        assert TOKEN not in str(req.url), "token leaked into a URL"
        assert TOKEN in req.headers["authorization"]
        body = req.content.decode("utf8", "ignore")
        if req.url.host == "rupload.facebook.com":
            op, vid = "upload", req.url.path.split("/")[-1]
        elif req.url.path.endswith("/video_reels"):
            q = httpx.QueryParams(body)
            op, vid = ("start", None) if '"start"' in body else ("schedule" if q["video_state"] == "SCHEDULED" else "finish", q["video_id"])
        elif req.method == "DELETE":
            op, vid = "delete", req.url.path.split("/")[-1]
        elif req.url.path.endswith("/thumbnails"):
            op, vid = "thumb", None
        elif req.url.path.endswith("/video_insights"):
            op, vid = "insights", None
        else:
            op, vid = "status" if "status" in req.url.params.get("fields", "") else "other", req.url.path.split("/")[-1]
        self.calls.append(op)
        f = self.fail.get(op)
        if f:
            r = f(vid)
            if isinstance(r, Exception):
                raise r
            if r is not None:
                return r
        if op == "start":
            vid = str(1000 + len(self.videos))
            self.videos[vid] = {"bytes": 0, "live": 0}
            return httpx.Response(200, json={"video_id": vid, "upload_url": f"https://rupload.facebook.com/video-upload/v26.0/{vid}"})
        if op == "upload":
            v = self.videos[vid]
            assert int(req.headers["offset"]) == v["bytes"]
            v["bytes"] += len(req.content)
            return httpx.Response(200, json={"success": True})
        if op == "schedule":
            t = datetime.fromtimestamp(int(q["scheduled_publish_time"]), UTC)
            if t - self.clock() < timedelta(minutes=10):
                return gerr(100, "scheduled_publish_time is too close")
            self.videos[vid]["at"] = t
            return httpx.Response(200, json={"success": True})
        if op == "delete":
            del self.videos[vid]
            return httpx.Response(200, json={"success": True})
        if vid in self.videos and self.videos[vid].get("at") and self.clock() >= self.videos[vid]["at"]:
            self.videos[vid]["live"] = 1
        if op == "finish":
            self.videos[vid]["live"] = int(self.auto_publish)
            return httpx.Response(200, json={"success": True})
        if op == "status":
            if vid not in self.videos:
                return gerr(100, "Object does not exist", error_subcode=33)
            v = self.videos[vid]
            if v.get("at") and not v["live"]:
                return httpx.Response(200, json={"status": {"video_status": "ready", "publishing_phase": {"status": "not_started", "publish_status": "scheduled"}}})
            return httpx.Response(200, json={"status": {"video_status": "ready", "uploading_phase": {"status": "complete", "bytes_transfered": v["bytes"]},
                                                        "processing_phase": {"status": "complete"}, "publishing_phase": {"status": "complete" if v["live"] else "not_started"}}})
        if op == "insights":
            name = req.url.params["metric"]
            vals = {"blue_reels_play_count": 500, "post_video_avg_time_watched": 21000, "post_video_social_actions": {"SHARE": 7, "COMMENT": 3},
                    "post_video_likes_by_reaction_type": {"REACTION_LIKE": 20, "REACTION_LOVE": 5}}
            if name not in vals:
                return gerr(100, "invalid metric")
            return httpx.Response(200, json={"data": [{"name": name, "values": [{"value": vals[name]}]}]})
        return httpx.Response(200, json={"permalink_url": f"/reel/{vid}/", "id": vid, "name": "Page"})

    @property
    def live(self):
        return sum(v["live"] for v in self.videos.values())


def gerr(code, msg="x", status=400, **k):
    return httpx.Response(status, json={"error": {"code": code, "message": msg, **k}})


class Storage:
    def __init__(self):
        self.files, self.deleted = {}, []

    def download(self, path, dest):
        dest.write_bytes(self.files[path])

    def delete(self, paths):
        self.deleted += paths


class Notes(list):
    def send(self, event, text=""):
        self.append(event)


class World:
    def __init__(self, dsn, **cfg):
        self.repo = Repo(dsn)
        self.repo.q("truncate stories, settings, api_logs, publishing_schedule cascade")
        self.cfg, self.graph, self.storage, self.notes, self.now = Config({**TIMES, "publishing.warmup": [], **cfg}), Graph(), Storage(), Notes(), NOON
        self.graph.clock = lambda: self.now
        self.meta = MetaClient(Http(transport=httpx.MockTransport(self.graph), sleep=lambda s: None), "PAGE", TOKEN)

    def pub(self, **k):
        return Publisher(self.repo, self.cfg, self.meta, self.storage, self.notes, clock=lambda: self.now, sleep=lambda s: None, poll_seconds=30).run(**k)

    def story(self, parts=1, kind="series", queue=None, theme="mercy", category="series"):
        s = self.repo.one("insert into stories(kind,category,title,theme,planned_parts) values(%s,%s,'S',%s,%s) returning id", kind, category, theme, parts)["id"]
        eps = [self.repo.one("insert into episodes(story_id,number,is_final,caption,status) values(%s,%s,%s,%s,'rendered') returning id",
                             s, n, n == parts, f"caption {n}")["id"] for n in range(1, parts + 1)]
        for n in (queue or range(1, parts + 1)):
            self.enqueue(eps[n - 1])
        return s, eps

    def enqueue(self, ep, status="ready"):
        data = f"video {ep}".encode()
        self.storage.files[f"v/{ep}.mp4"] = data
        self.repo.q("insert into generated_videos(episode_id,storage_path,sha256,duration,width,height,bytes) values(%s,%s,%s,50,1080,1920,1)",
                    ep, f"v/{ep}.mp4", hashlib.sha256(data).hexdigest())
        self.repo.q("insert into content_queue(episode_id,status) values(%s,%s)", ep, status)

    def queue(self, ep):
        return self.repo.one("select * from content_queue where episode_id=%s", ep)

    def history(self, ep):
        return self.repo.q("select * from publishing_history where episode_id=%s order by id", ep)


@pytest.fixture
def w(dsn):
    return World(dsn)


def test_publishes_and_records(w):
    s, (ep,) = w.story(1, "standalone")
    r = w.pub()
    assert r["action"] == "published" and r["permalink"].endswith("/reel/1000/")
    assert w.graph.live == 1 and w.queue(ep)["status"] == "published" and "published" in w.notes
    assert w.repo.one("select status from stories where id=%s", s)["status"] == "completed"


def test_series_order_is_never_broken(w):
    s, eps = w.story(3, queue=[3, 2, 1])                       # queued in the wrong order on purpose
    seen = []
    for _ in range(4):
        r = w.pub(force=True)
        seen.append(r.get("episode_id"))
        w.now += timedelta(hours=2)
    assert seen == [str(e) for e in eps] + [None]
    assert w.repo.one("select status from stories where id=%s", s)["status"] == "completed"


def test_missing_part_blocks_the_next_until_admin_override(w):
    _, eps = w.story(3, queue=[1, 3])
    assert w.pub(force=True)["action"] == "published"
    assert w.pub(force=True)["action"] == "none"                # part 2 does not exist yet
    assert w.pub(force=True, episode_id=eps[2])["action"] == "none"
    w.repo.q("update episodes set order_override=true where id=%s", eps[2])
    assert w.pub(force=True)["episode_id"] == str(eps[2])


def test_crash_right_after_finish_never_uploads_twice(w, monkeypatch):
    _, (ep,) = w.story(1, "standalone")
    real = MetaClient.finish
    monkeypatch.setattr(MetaClient, "finish", lambda self, *a: (real(self, *a), (_ for _ in ()).throw(KeyboardInterrupt()))[0])
    with pytest.raises(KeyboardInterrupt):
        w.pub()
    monkeypatch.setattr(MetaClient, "finish", real)
    assert w.graph.live == 1 and w.history(ep)[0]["state"] == "finishing"
    r = w.pub(force=True)
    assert r["reconciled"][0]["action"] == "published" and r["action"] == "none"
    assert w.graph.calls.count("upload") == 1 and w.graph.live == 1


def test_lost_finish_reply_and_lost_finish_request(w):
    _, (ep,) = w.story(1, "standalone")
    w.graph.fail["finish"] = lambda v: httpx.ReadTimeout("lost")   # request never took effect
    assert w.pub()["action"] == "processing"
    w.graph.fail.clear()
    w.now += timedelta(minutes=5)
    assert w.pub()["reconciled"][0]["action"] == "waiting"
    w.now += timedelta(minutes=40)
    assert w.pub()["reconciled"][0]["action"] == "finish_repeated"
    assert w.pub()["reconciled"][0]["action"] == "published"
    assert w.graph.calls.count("start") == 1 and w.graph.live == 1


def test_unknown_for_a_day_goes_to_the_administrator(w):
    _, (ep,) = w.story(1, "standalone")
    w.graph.auto_publish = False
    w.pub()
    w.graph.fail["status"] = lambda v: gerr(100, "does not exist")
    w.now += timedelta(hours=25)
    assert w.pub(force=True)["reconciled"][0]["action"] == "needs_review"
    assert w.pub(force=True)["action"] == "none" and w.graph.calls.count("start") == 1
    assert w.repo.resolve_review(ep, True, w.now) and w.queue(ep)["status"] == "published"


def test_two_runs_at_once_make_one_post(w):
    w.story(1, "standalone"), w.story(1, "standalone")
    ts = [threading.Thread(target=w.pub) for _ in range(4)]
    [t.start() for t in ts], [t.join() for t in ts]
    assert w.graph.live == 1
    assert "minutes since" in w.pub()["reason"]


def test_database_refuses_a_second_publication(w):
    _, (ep,) = w.story(1, "standalone")
    w.pub()
    with pytest.raises(psycopg.errors.UniqueViolation):
        w.repo.q("insert into publishing_history(episode_id,page_id,caption) values(%s,'PAGE','x')", ep)


def test_block_pauses_everything(w):
    _, (ep,) = w.story(1, "standalone")
    w.graph.fail["start"] = lambda v: gerr(368, "temporarily blocked")
    assert w.pub()["action"] == "blocked" and w.notes == ["blocked"]
    w.graph.fail.clear()
    w.now += timedelta(hours=47)
    assert "paused" in w.pub(force=True)["reason"] and w.queue(ep)["retry_count"] == 0
    w.now += timedelta(hours=2)
    assert w.pub(force=True)["action"] == "published"


def test_transient_failures_back_off_then_give_up(w):
    _, (ep,) = w.story(1, "standalone")
    w.graph.fail["start"] = lambda v: gerr(2, "try later", 500)
    waits = []
    for n in range(5):
        r = w.pub(force=True)
        q = w.queue(ep)
        assert r["action"] == ("failed" if n == 4 else "retry_later") and q["retry_count"] == n + 1
        if n < 4:
            waits.append((q["next_attempt_at"] - w.now).total_seconds() / 60)
            assert w.pub(force=True)["action"] == "none"         # not before the backoff ends
            w.now = q["next_attempt_at"]
    assert waits == [15, 30, 60, 120] and w.queue(ep)["status"] == "failed"


def test_interrupted_upload_resumes(w):
    w.story(1, "standalone")
    state = {"n": 0}

    def half(vid):
        state["n"] += 1
        if state["n"] == 1:
            w.graph.videos[vid]["bytes"] = 10
            return httpx.ConnectError("dropped")
    w.graph.fail["upload"] = half
    assert w.pub()["action"] == "published" and w.graph.calls.count("start") == 1


def test_auth_and_quota_do_not_use_up_attempts(w):
    _, (ep,) = w.story(1, "standalone")
    for code, action in ((190, "auth_error"), (613, "quota_error")):
        w.graph.fail["start"] = lambda v, c=code: gerr(c, "no")
        assert w.pub(force=True)["action"] == action
        w.now += timedelta(hours=2)
    assert w.queue(ep)["retry_count"] == 0 and w.queue(ep)["status"] == "ready"


def test_modes(w):
    _, (a,) = w.story(1, "standalone")
    w.repo.set_setting("publish_mode", "queue_only")
    assert w.pub()["action"] == "none"
    w.repo.set_setting("publish_mode", "approval")
    assert w.pub(force=True)["action"] == "none"
    w.repo.q("update content_queue set approved_at=now() where episode_id=%s", a)
    assert w.pub()["action"] == "published"


def test_error_codes():
    def call(code, **k):
        m = MetaClient(Http(transport=httpx.MockTransport(lambda r: gerr(code, "needs pages_manage_posts", **k)), sleep=lambda s: None), "P", TOKEN)
        m.start_reel()
    for code, exc in ((190, AuthError), (200, AuthError), (10, AuthError), (4, QuotaError), (80001, QuotaError), (368, PublishingBlocked)):
        with pytest.raises(exc) as e:
            call(code)
        if code == 200:
            assert "pages_manage_posts" in str(e.value)


def test_schedule_rules():
    cfg = Config({**TIMES, "publishing.warmup": []})
    at = lambda h, m=0, d=28: datetime(2026, 12, d, h, m, tzinfo=UTC) + timedelta(hours=5)     # New York winter time
    assert not decide(at(6, 59), cfg, [], None)[0] and decide(at(7), cfg, [], None)[0]
    assert not decide(at(9), cfg, [at(7)], None)[0]
    assert decide(at(23), cfg, [at(7)], None)[0]                                     # slots missed by cron are caught up
    assert not decide(at(23), cfg, [at(7), at(22, 30)], None)[0]                     # but never back to back
    assert not decide(at(23, 30), cfg, [at(7 + 2 * i) for i in range(6)], None)[0]   # daily ceiling
    assert not decide(at(7, 30, 29), cfg, [at(22, 0) + timedelta(minutes=i) for i in range(25)], None)[0]   # rolling cap
    cfg.set("publishing.warmup", [2, 3])
    assert not decide(at(23), cfg, [at(7), at(21)], at(7))[0]
    assert decide(at(23, 30, 29), cfg, [at(7, 0, 29), at(13, 0, 29)], at(7))[0]


def test_cleanup_and_metrics(w):
    _, (ep,) = w.story(1, "standalone")
    w.pub()
    assert metrics.collect(w.repo, w.cfg, w.meta, now=w.now)["saved"] == 1
    m = w.repo.one("select * from reel_metrics")
    assert (m["plays"], m["avg_watch_ms"], m["shares"], m["comments"], m["reactions"]) == (500, 21000, 7, 3, 25)
    assert cleanup(w.repo, w.cfg, w.storage, clock=lambda: w.now) == 0
    assert cleanup(w.repo, w.cfg, w.storage, clock=lambda: w.now + timedelta(days=4)) == 1
    assert w.storage.deleted == [f"v/{ep}.mp4"]


def test_weights_are_bounded_and_need_samples():
    def rows(theme, n, watch, shares, plays=1000):
        return [{"theme": theme, "category": "c", "kind": "series", "plays": plays, "avg_watch_ms": watch, "shares": shares, "duration": 50.0} for _ in range(n)]

    class R:
        def __init__(self, r):
            self.r = r

        def performance_rows(self):
            return self.r
    assert performance_analyzer.weights(R(rows("a", 4, 9000, 1))) == {"theme": {}, "category": {}}
    t = performance_analyzer.weights(R(rows("good", 30, 45000, 40) + rows("bad", 30, 5000, 0, 5000) + rows("new", 2, 50000, 90)))["theme"]
    assert 1 < t["good"] <= 1.4 and 0.7 <= t["bad"] < 1 and t["new"] == 1.0


def test_telegram_is_silent_safe_and_redacted(monkeypatch):
    sent = []

    def handler(r):
        sent.append(json.loads(r.content)["text"])
        return httpx.Response(200, json={})
    http = Http(transport=httpx.MockTransport(handler), sleep=lambda s: None)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    assert Notifier(Config(), http).send("published", "x") is False
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abcdef"), monkeypatch.setenv("TELEGRAM_CHAT_ID", "1"), monkeypatch.setenv("META_PAGE_ACCESS_TOKEN", TOKEN)
    assert Notifier(Config(), http).send("auth", f"bad {TOKEN}") and TOKEN not in sent[0]
    broken = Http(transport=httpx.MockTransport(lambda r: httpx.Response(500)), sleep=lambda s: None)
    assert Notifier(Config(), broken).send("auth", "x") is False


def test_a_reel_rejected_while_facebook_processes_it_is_not_posted_again(w):
    _, (ep,) = w.story(1, "standalone")
    w.graph.auto_publish = False
    assert w.pub()["action"] == "processing"
    w.repo.q("update content_queue set status='rejected' where episode_id=%s", ep)
    w.graph.fail["status"] = lambda v: httpx.Response(200, json={"status": {"video_status": "error"}})
    w.now += timedelta(hours=1)
    w.pub(force=True)
    w.graph.fail.clear()
    w.now += timedelta(hours=5)
    assert w.pub(force=True)["action"] == "none" and w.queue(ep)["status"] == "rejected" and w.graph.calls.count("start") == 1


def test_late_confirmation_still_gets_its_cover(w):
    _, (ep,) = w.story(1, "standalone")
    w.repo.q("update generated_videos set thumb_path='t.jpg'")
    w.storage.files["t.jpg"] = b"JPEG"
    w.graph.auto_publish = False
    assert w.pub()["action"] == "processing"
    w.graph.videos["1000"]["live"] = 1
    assert w.pub()["reconciled"][0]["action"] == "published" and w.graph.calls.count("thumb") == 1


# ---- scheduling through Facebook -------------------------------------------------------------------------------------
NY = lambda h, m=0, d=28: datetime(2026, 12, d, h, m, tzinfo=UTC) + timedelta(hours=5)  # noqa: E731  New York winter time


def test_the_exact_slot_time_is_sent_and_only_one_reel_is_planned(w):
    _, eps = w.story(3)
    w.now = NY(4)
    assert w.pub()["action"] == "none"                         # more than 90 minutes ahead
    w.now = NY(5, 37)
    r = w.pub()
    assert r["action"] == "scheduled" and w.graph.videos["1000"]["at"] == NY(7) and w.graph.live == 0
    assert w.history(eps[0])[0]["state"] == "scheduled" and w.history(eps[0])[0]["scheduled_for"] == NY(7)
    for minute in (40, 55):
        w.now = NY(5, minute)
        assert w.pub()["reason"].startswith("the next Reel is already planned")
    w.now = NY(8, 45)                                          # cron slept through the slot: the Reel went live on time anyway
    r = w.pub()
    assert r["reconciled"][0]["action"] == "published" and w.history(eps[0])[0]["published_at"] == NY(7)
    assert r["action"] == "scheduled" and r["episode_id"] == str(eps[1]) and w.graph.videos["1001"]["at"] == NY(10)
    assert w.graph.calls.count("upload") == 2 and w.graph.live == 1


def test_a_whole_day_lands_exactly_on_the_slots(w):
    w.story(5), w.story(5)
    w.now = NY(3)
    while w.now < NY(23, 59):
        w.pub()
        w.now += timedelta(minutes=37)                         # an unreliable cron
    times = [h["published_at"] for h in w.repo.q("select published_at from publishing_history where state='published' order by 1")]
    assert times == [NY(7), NY(10), NY(12, 30), NY(15, 30), NY(18, 30), NY(21)] and w.graph.live == 6


def test_a_missed_or_close_slot_is_posted_directly(w):
    w.story(1, "standalone"), w.story(1, "standalone")
    w.now = NY(6, 55)
    assert w.pub()["action"] == "none" and not w.graph.calls    # 5 minutes ahead is too close to schedule
    w.now = NY(7, 10)
    assert w.pub()["action"] == "published" and "schedule" not in w.graph.calls


def test_refused_scheduling_falls_back_to_direct_posting(w):
    _, (ep,) = w.story(1, "standalone")
    w.graph.fail["schedule"] = lambda v: gerr(100, "scheduling not allowed")
    w.now = NY(6)
    assert w.pub()["action"] == "scheduling_refused" and w.queue(ep)["retry_count"] == 0
    w.now = NY(6, 20)
    assert w.pub()["action"] == "none" and w.graph.calls.count("schedule") == 1
    w.now = NY(7, 5)
    assert w.pub()["action"] == "published" and w.graph.live == 1
    w.cfg.set("publishing.scheduling", "direct")
    w.story(1, "standalone")
    w.now = NY(9)
    assert w.pub()["action"] == "none"


def test_crash_after_scheduling_never_uploads_twice(w, monkeypatch):
    _, (ep,) = w.story(1, "standalone")
    real = MetaClient.finish
    monkeypatch.setattr(MetaClient, "finish", lambda self, *a: (real(self, *a), (_ for _ in ()).throw(KeyboardInterrupt()))[0])
    w.now = NY(6)
    with pytest.raises(KeyboardInterrupt):
        w.pub()
    monkeypatch.setattr(MetaClient, "finish", real)
    assert w.history(ep)[0]["state"] == "finishing"
    w.now = NY(6, 15)
    assert w.pub()["reconciled"][0]["action"] == "scheduled" and w.history(ep)[0]["state"] == "scheduled"
    w.now = NY(7, 1)
    assert w.pub()["reconciled"][0]["action"] == "published" and w.graph.calls.count("upload") == 1 and w.graph.live == 1


def test_a_lost_schedule_request_is_repaired_with_the_same_video(w):
    w.story(1, "standalone")
    w.graph.fail["schedule"] = lambda v: httpx.ReadTimeout("lost")
    w.now = NY(6)
    assert w.pub()["action"] == "processing"
    w.now = NY(7, 10)
    assert w.pub()["reconciled"][0]["action"] == "waiting"      # grace period
    w.now = NY(7, 25)
    assert w.pub()["reconciled"][0]["action"] == "finish_repeated"
    assert w.pub()["reconciled"][0]["action"] == "published" and w.graph.calls.count("start") == 1 and w.graph.live == 1


def planner(w):
    return Publisher(w.repo, w.cfg, w.meta, w.storage, w.notes, clock=lambda: w.now, sleep=lambda s: None)


def test_cancelling_a_planned_reel(w):
    _, (ep,) = w.story(1, "standalone")
    w.now = NY(6)
    w.pub()
    w.graph.fail["delete"] = lambda v: httpx.Response(200, json={"success": True})      # says yes, but the video is still there
    assert planner(w).cancel(episode_id=ep)[0]["action"] == "kept" and w.history(ep)[0]["state"] == "scheduled" and "publish_failed" in w.notes
    w.graph.fail.clear()
    assert planner(w).cancel(episode_id=ep)[0]["action"] == "cancelled" and not w.graph.videos
    assert w.queue(ep)["status"] == "ready" and w.history(ep)[0]["state"] == "failed"
    assert w.pub()["action"] == "scheduled"                    # free again
    w.now = NY(6, 59)
    assert planner(w).cancel()[0]["action"] == "kept"           # too close to its time
    w.now = NY(7, 1)
    assert planner(w).cancel()[0]["action"] == "already_live" and w.graph.calls.count("delete") == 2 and w.graph.live == 1


def test_stopping_takes_the_planned_reel_back_but_a_facebook_block_does_not(w):
    _, (ep,) = w.story(1, "standalone")
    w.now = NY(6)
    w.pub()
    w.repo.set_setting("publish_mode", "queue_only")
    assert w.pub()["cancelled"][0]["action"] == "cancelled" and not w.graph.videos
    w.repo.set_setting("publish_mode", "auto")
    assert w.pub()["action"] == "scheduled"
    until = (w.now + timedelta(hours=48)).isoformat()
    w.repo.set_setting("publishing_paused_until", until), w.repo.set_setting("publishing_blocked_until", until)
    assert "paused" in w.pub()["reason"] and w.graph.videos and w.history(ep)[-1]["state"] == "scheduled"
    w.repo.set_setting("publishing_blocked_until", None)        # a pause set by a person
    assert w.pub()["cancelled"][0]["action"] == "cancelled"


def test_reject_command_cancels_at_facebook_first(w, monkeypatch, capsys):
    from src import cli
    _, (ep,) = w.story(1, "standalone")
    w.now = NY(6)
    w.pub()
    monkeypatch.setenv("META_PAGE_ID", "PAGE")
    app = type("A", (), {"cfg": w.cfg, "repo": w.repo, "publisher": lambda self: planner(w)})()
    w.graph.fail["delete"] = lambda v: gerr(2, "try later", 500)
    assert cli.taken_back(app, episode_id=ep) is False
    w.graph.fail.clear()
    cli.show_schedule(app, days=2, now=w.now)
    out = capsys.readouterr().out
    assert "Mon 28 Dec 07:00" in out and "Mon 28 Dec 17:45" in out and "planned  S" in out and out.count("open") == 11
    assert cli.taken_back(app, episode_id=ep) and not w.graph.videos


def test_daylight_saving_and_jitter():
    import random
    cfg = Config({**TIMES, "publishing.warmup": []})
    assert [day_slots(cfg, datetime(2027, 3, d).date(), None)[0].hour for d in (13, 14)] == [12, 11]        # 07:00 in New York before and after the change
    assert [day_slots(cfg, datetime(2027, 11, d).date(), None)[0].hour for d in (6, 7)] == [11, 12]
    assert plan(datetime(2027, 3, 14, 10, 0, tzinfo=UTC), cfg, [], None)[2] == datetime(2027, 3, 14, 11, 0, tzinfo=UTC)
    cfg.set("publishing.jitter_minutes", 8)
    when = {plan(NY(6), cfg, [], None, rng=random.Random(i))[2] for i in range(20)}
    assert len(when) > 10 and all(NY(7) <= t <= NY(7, 8) for t in when)
    assert plan(NY(6), cfg, [NY(6, 20, 27) + timedelta(hours=23, minutes=30)], None)[2] is None              # would be too close to the last Reel


def test_the_best_waiting_reel_goes_first(w):
    eps = [w.story(1, "standalone")[1][0] for _ in range(3)]
    for e, v in zip(eps, (74, 93, 81), strict=True):
        w.repo.q("update episodes set script = coalesce(script, '{}'::jsonb) || jsonb_build_object('viral_score', %s::numeric) where id=%s", v, e)
    assert str(w.repo.peek_publishable(w.now)["episode_id"]) == str(eps[1])
