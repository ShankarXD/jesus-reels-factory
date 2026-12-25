"""python -m src.cli <command>. Every workflow and every manual action goes through here."""
import argparse
import json
import logging
import sys
import time
from datetime import UTC, datetime, timedelta

from .config import Config, redact, setup_logging
from .errors import AuthError, FactoryError
from .http import Http

log = logging.getLogger("cli")


class App:
    """Builds only what a command needs, so publishing does not require the rendering packages."""

    def __init__(self):
        from .database.repository import Repo
        from .notifications.telegram import Notifier
        self.cfg = Config()
        self.repo = Repo(self.cfg.env("DATABASE_URL", True))
        self.http = Http(self.repo.log_api)
        self.notify = Notifier(self.cfg, self.http, self.repo)

    def storage(self):
        from .storage import SupabaseStorage
        return SupabaseStorage(self.http, self.cfg.env("SUPABASE_URL", True), self.cfg.env("SUPABASE_SERVICE_ROLE_KEY", True))

    def meta(self):
        from .publishing.meta_client import MetaClient
        return MetaClient(self.http, self.cfg.env("META_PAGE_ID", True), self.cfg.env("META_PAGE_ACCESS_TOKEN", True), self.cfg["meta.graph_version"])

    def publisher(self):
        from .publishing.publisher import Publisher
        return Publisher(self.repo, self.cfg, self.meta(), self.storage(), self.notify)

    def pipeline(self):
        from .ai.llm import GeminiLLM, make_llm
        from .pipeline import Pipeline
        from .video.models_download import ensure
        from .video.scene_generator import SceneGenerator
        from .video.video_provider import make_images, make_motion
        c = self.cfg
        ensure(c, ("depth", "kokoro"))
        fb = c["images.fallback"]
        st = self.storage()
        llm = make_llm(c, self.http)
        eyes = llm if hasattr(llm, "vision") else GeminiLLM(self.http, c.env("GEMINI_API_KEY"), c["llm.gemini_models"]) if c.env("GEMINI_API_KEY") else None
        scenes = SceneGenerator(c, self.repo, st, make_images(c["images.provider"], c, self.http, self.repo),
                                make_images(fb, c, self.http, self.repo) if fb else None, make_motion(c, self.http, self.repo), eyes)
        return Pipeline(self.repo, c, self.http, llm, st, scenes, self.notify)


def doctor(app: App) -> int:
    """Tries every connection once and says in plain words what is missing."""
    c, bad = app.cfg, 0

    def gemini():
        app.http.request("gemini", "check", "GET", "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1", headers={"x-goog-api-key": c.env("GEMINI_API_KEY", True)}, retries=0)

    def cloudflare():
        app.http.request("cloudflare", "check", "GET", f"https://api.cloudflare.com/client/v4/accounts/{c.env('CLOUDFLARE_ACCOUNT_ID', True)}/ai/models/search?per_page=1",
                         headers={"Authorization": f"Bearer {c.env('CLOUDFLARE_API_TOKEN', True)}"}, retries=0)
    checks = {"Database": lambda: app.repo.one("select count(*) from stories"), "Storage": lambda: app.storage().ensure()}
    if c["llm.provider"] == "gemini":
        checks["Gemini"] = gemini
    if c["images.provider"] == "cloudflare":
        checks["Cloudflare"] = cloudflare
    checks["Facebook Page"] = lambda: app.meta().check_token()
    for name, fn in checks.items():
        try:
            r = fn()
            print(f"OK    {name}" + (f"  {json.dumps(r, default=str)}" if name == "Facebook Page" and r else ""))
        except Exception as e:
            bad += 1
            print(f"FAIL  {name}: {redact(e)[:300]}")
    print("Telegram: " + ("configured" if c.env("TELEGRAM_BOT_TOKEN") else "not configured (optional)"))
    return bad


def recover(app: App) -> dict:
    """Runs on a schedule. Settles unknown outcomes, frees storage, collects statistics, warns before keys expire."""
    from .analytics import metrics
    from .publishing import publisher
    out = {}
    if app.cfg.env("META_PAGE_ACCESS_TOKEN"):
        try:
            t = app.meta().check_token()
            out["facebook"] = "ok"
            ends = min((x for x in (t.get("expires_at"), t.get("data_access_expires_at")) if x), default=None)   # 0 means never
            if ends and (days := int((ends - time.time()) / 86400)) <= 10:
                app.notify.send("auth", f"The Facebook key expires in {days} days. Renew META_PAGE_ACCESS_TOKEN.")
                out["facebook"] = f"expires in {days} days"
        except AuthError as e:
            app.notify.send("auth", str(e))
            out["facebook"] = "needs a new key"
        except FactoryError as e:                 # Facebook is down for a moment: the rest still has to run
            out["facebook"] = f"not checked: {redact(e)[:120]}"
        out["cleanup"] = publisher.cleanup(app.repo, app.cfg, app.storage())
        try:
            out["metrics"] = metrics.collect(app.repo, app.cfg, app.meta())
        except FactoryError as e:
            out["metrics"] = f"skipped: {redact(e)[:120]}"
    app.repo.prune()
    out["blocked_series"] = [f"{r['series']} part {r['number']} ({r['id']})" for r in app.repo.needs_decision()]
    if out["blocked_series"]:
        app.notify.send("needs_decision", "Retry or abandon (if Facebook never confirmed it: mark-live or mark-not-live): " + "; ".join(out["blocked_series"]))
    return out


def taken_back(app: App, **which) -> bool:
    """Cancels what Facebook already holds for later. False when Facebook did not confirm it, so nothing else may change."""
    page = app.cfg.env("META_PAGE_ID")
    if not page or not app.repo.planned(page, **which):
        return True
    r = app.publisher().cancel(**which)
    print("on Facebook:", redact(json.dumps(r, default=str)))
    return all(x["action"] == "cancelled" for x in r)


def show_schedule(app: App, days=7, now=None):
    """The next slots in Page time and Nepal time, with the Reels that are live or planned."""
    from zoneinfo import ZoneInfo

    from .scheduler.publishing_scheduler import day_slots
    c, now, page = app.cfg, now or datetime.now(UTC), app.cfg.env("META_PAGE_ID", True)
    tz, home = ZoneInfo(c["publishing.timezone"]), ZoneInfo("Asia/Kathmandu")
    today, slots = now.astimezone(tz).date(), app.repo.schedule_slots() or None
    first = app.repo.publication_times(page, now)[1]
    rows = app.repo.calendar(page, datetime.combine(today, datetime.min.time(), tz))
    print(f"{'Page time (' + c['publishing.timezone'] + ')':36}{'Nepal time':22}Reel")
    for d in range(days):
        day = today + timedelta(days=d)
        filled = [r for r in rows if r["t"].astimezone(tz).date() == day]
        times = day_slots(c, day, first.astimezone(tz).date() if first else None, slots)
        for n in range(max(len(times), len(filled))):
            r = filled[n] if n < len(filled) else None
            t = r["t"] if r else times[n]
            what = {"published": "live", "scheduled": "planned"}.get(r["state"], "being confirmed") if r else "missed, posts soon" if t <= now else "open"
            name = (r["story_title"] + (f" (Part {r['number']})" if r["kind"] == "series" else "")) if r else ""
            print(f"{t.astimezone(tz):%a %d %b %H:%M}".ljust(36) + f"{t.astimezone(home):%a %d %b %H:%M}".ljust(22) + f"{what}  {name}".rstrip())


def main(argv=None) -> int:
    setup_logging()
    p = argparse.ArgumentParser(prog="factory")
    s = p.add_subparsers(dest="cmd", required=True)
    for n in ("migrate", "bootstrap", "doctor", "recover", "status", "schedule"):
        s.add_parser(n)
    g = s.add_parser("generate")
    g.add_argument("--count", type=int)
    g.add_argument("--kind", choices=["standalone", "series"])
    s.add_parser("preview")
    b = s.add_parser("publish")
    b.add_argument("--force", action="store_true", help="ignore the time slots (never the order, limits or duplicate protection)")
    b.add_argument("--episode")
    for n in ("approve", "reject", "retry", "allow-order", "abandon", "mark-live", "mark-not-live"):
        x = s.add_parser(n)
        x.add_argument("id", nargs="?" if n in ("approve", "retry") else None)
    m = s.add_parser("mode")
    m.add_argument("value", choices=["auto", "approval", "queue_only"])
    s.add_parser("resume-publishing")
    a = p.parse_args(argv)
    try:
        app = App()
        if a.cmd in ("migrate", "bootstrap"):
            from .database.migrate import migrate
            print("applied:", migrate(app.repo.dsn) or "nothing new")
            if a.cmd == "bootstrap":
                return 1 if doctor(app) else 0            # creates the storage bucket too
        elif a.cmd == "doctor":
            return 1 if doctor(app) else 0
        elif a.cmd == "generate":
            r = app.pipeline().run(a.count, a.kind)
            print(redact(json.dumps(r, default=str)))
            return 1 if r["made"] == 0 and r.get("failed_attempts") else 0
        elif a.cmd == "preview":                  # newest unpublished Reel -> out/, which the manual workflow offers as a download
            from pathlib import Path
            r = app.repo.one("""select v.storage_path, v.thumb_path, e.title, e.caption from generated_videos v join episodes e on e.id=v.episode_id
                                join content_queue q on q.episode_id=e.id where q.status<>'published' and v.purged_at is null order by v.created_at desc limit 1""")
            if not r:
                print("nothing to preview")
                return 0
            app.storage().download(r["storage_path"], Path("out/reel.mp4"))
            app.storage().download(r["thumb_path"], Path("out/cover.jpg"))
            Path("out/caption.txt").write_text(r["title"] + "\n\n" + r["caption"], encoding="utf-8")
            print("ready:", r["title"])
        elif a.cmd == "publish":
            print(redact(json.dumps(app.publisher().run(force=a.force, episode_id=a.episode), default=str)))
        elif a.cmd == "recover":
            print(redact(json.dumps(recover(app), default=str)))
        elif a.cmd == "status":
            for r in app.repo.overview():
                part = f"{r['number']}/{r['total']}" if r["kind"] == "series" else "single"
                print(redact(f"{r['id']}  {part:7} {r['made']:9} {r['queue']:18} {(r['series'] + ' / ' if r['kind'] == 'series' else '') + r['title']}  {r['error']}"))
            print("mode:", app.repo.get_setting("publish_mode") or app.cfg["publishing.mode"], "| waiting:", app.repo.backlog())
        elif a.cmd == "approve":
            print("approved:", app.repo.approve(a.id))
        elif a.cmd == "retry":
            print("will retry:", app.repo.reset_failed(a.id) + app.repo.requeue_failed(a.id))
        elif a.cmd == "schedule":
            show_schedule(app)
        elif a.cmd == "reject":
            if not taken_back(app, episode_id=a.id):
                return 1
            app.repo.reject(a.id)
        elif a.cmd == "allow-order":
            app.repo.allow_out_of_order(a.id)
        elif a.cmd == "abandon":
            sid = app.repo.episode(a.id)["story_id"]
            if not taken_back(app, story_id=sid):
                return 1
            app.repo.abandon(sid)
        elif a.cmd in ("mark-live", "mark-not-live"):
            print("settled:", app.repo.resolve_review(a.id, a.cmd == "mark-live", datetime.now(UTC)))
        elif a.cmd == "mode":
            app.repo.set_setting("publish_mode", a.value)
            if a.value == "queue_only":
                taken_back(app)
            print("mode:", a.value, "| run 'approve' to release Reels that are held or wait for approval")
        elif a.cmd == "resume-publishing":
            app.repo.set_setting("publishing_paused_until", None)
        return 0
    except FactoryError as e:
        log.error("%s", e)
        return 1
    except Exception:                             # logs are public: tracebacks go through the redacting formatter too
        log.exception("unexpected error")
        return 1


if __name__ == "__main__":
    sys.exit(main())
