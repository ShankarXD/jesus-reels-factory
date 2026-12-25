"""Publishes at most one Reel per run and survives being killed at any line.

Publication states:  started -> uploaded -> finishing -> (scheduled ->) published
`finishing` is written BEFORE Meta is asked to publish. From then on the Reel might be live, so the same video id is
followed until Meta gives a definite answer. A new upload is allowed only when it is certain nothing went live.

With native scheduling the next Reel is handed to Facebook before its slot and Facebook publishes it at the exact time.
Only one Reel is ever planned ahead; the next one is claimed after that one is confirmed live."""
import logging
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from ..config import redact
from ..errors import AuthError, FactoryError, PermanentError, PublishingBlocked, QuotaError, TransientError
from ..quality.duplicate_detector import sha256
from ..scheduler import publishing_scheduler
from . import reel_uploader

log = logging.getLogger("publisher")
MAX_ATTEMPTS = 5
STALE = timedelta(minutes=30)        # a run this old is dead: workflow timeouts are shorter
UNKNOWN_LIMIT = timedelta(hours=24)
GRACE = timedelta(minutes=20)        # Facebook may publish a scheduled Reel a little late
SHORTEST_LEAD = timedelta(minutes=10, seconds=30)
TOO_LATE = timedelta(minutes=2)      # this close to its time a scheduled Reel can no longer be cancelled safely


def utcnow():
    return datetime.now(UTC)


def label(i) -> str:
    return f"{i['story_title']} (Part {i['number']})" if i["kind"] == "series" else i["story_title"]


class Publisher:
    def __init__(self, repo, cfg, meta, storage, notifier, clock=utcnow, sleep=time.sleep, poll_seconds=240):
        self.repo, self.cfg, self.meta, self.storage = repo, cfg, meta, storage
        self.notify, self.clock, self.sleep, self.poll_seconds = notifier, clock, sleep, poll_seconds

    def run(self, force=False, episode_id=None) -> dict:
        """force: skip the schedule and queue_only mode. Never skips pause, approval, series order or the 24-hour cap."""
        out = {"action": "none", "reason": "", "reconciled": []}
        until = self._paused_until()
        try:
            out["reconciled"] = self.reconcile()
        except PublishingBlocked as e:
            return {**out, **self._pause(e)}
        except AuthError as e:
            self.notify.send("auth", str(e))
            return {**out, "action": "auth_error", "reason": redact(e)}
        if until or (until := self._paused_until()):
            if self.repo.get_setting("publishing_blocked_until") != until.isoformat():      # paused by a person, not by Facebook
                out["cancelled"] = self.cancel(reason="publishing is paused")
            return {**out, "reason": f"publishing is paused until {until:%Y-%m-%d %H:%M} UTC"}
        mode = self._mode()
        if mode == "queue_only" and not force:
            return {**out, "cancelled": self.cancel(reason="mode is queue_only"), "reason": "mode is queue_only"}
        now, slots = self.clock(), self.repo.schedule_slots() or None

        def due(times, first):
            if force:
                n = sum(t > now - timedelta(hours=24) for t in times)
                return (False, "the rolling 24-hour limit is reached") if n >= self.cfg["publishing.rolling_24h_cap"] else (True, "forced")
            return publishing_scheduler.plan(now, self.cfg, times, first, slots, native=self._native())

        item, why = self.repo.next_publishable(now, self.meta.page_id, due, episode_id, approval=mode == "approval",
                                               allow_held=bool(force and episode_id), ahead_after=None if force else now - GRACE)
        if not item:
            return {**out, "reason": why}
        return {**out, "episode_id": str(item["episode_id"]), **self._publish(item)}

    def _mode(self) -> str:
        return self.repo.get_setting("publish_mode") or self.cfg["publishing.mode"]

    def _native(self) -> bool:
        if self.cfg["publishing.scheduling"] != "native" or not getattr(self.meta, "can_schedule", False):
            return False
        refused = self.repo.get_setting("scheduling_refused_at")            # Meta said no: post directly for a day, then ask again
        return not refused or self.clock() - datetime.fromisoformat(refused) > timedelta(hours=24)

    # ---- one Reel --------------------------------------------------------
    def _publish(self, i) -> dict:
        pub, vid = i["publication_id"], None
        with tempfile.TemporaryDirectory() as d:
            try:
                video, thumb = Path(d) / "reel.mp4", None
                if not (i["caption"] or "").strip():
                    raise PermanentError("the caption is empty")
                self.storage.download(i["storage_path"], video)
                if sha256(video) != i["sha256"]:
                    raise TransientError("the downloaded video does not match its checksum")
                thumb = self._cover(i, d)
                vid = self.meta.start_reel()
                self.repo.publication_state(pub, "started", self.clock(), vid)
                reel_uploader.upload(self.meta, vid, video, sleep=self.sleep)
                self.repo.publication_state(pub, "uploaded", self.clock())
            except FactoryError as e:                       # nothing can be live yet
                return self._not_live(i, e)
            self.repo.publication_state(pub, "finishing", self.clock())
            if i.get("scheduled_for"):
                return self._schedule(i, vid, thumb)
            try:
                self.meta.finish(vid, i["caption"])
            except TransientError as e:                     # may or may not be live: only status() may decide
                log.warning("finish outcome unknown: %s", redact(e)[:200])
            except FactoryError as e:                       # first call, clear refusal
                return self._not_live(i, e)
            return self._await(i, vid, thumb)

    def _schedule(self, i, vid, thumb) -> dict:
        when = i["scheduled_for"]
        if when - self.clock() < SHORTEST_LEAD:             # the upload took too long: post it directly at the slot
            self.repo.release(i["publication_id"], i["episode_id"], self.clock(), "too late to schedule", retry_at=when, count=False)
            return {"action": "retry_later", "reason": "the upload took too long to schedule, the Reel is posted at its slot"}
        try:
            self.meta.finish(vid, i["caption"], when)
        except TransientError as e:                         # Facebook may hold it: later runs follow this same video id
            log.warning("scheduling outcome unknown: %s", redact(e)[:200])
            return {"action": "processing", "reason": "scheduling not confirmed yet, the next run checks", "video_id": vid}
        except PermanentError as e:                         # clear refusal: nothing is planned, so post at the slot instead
            now = self.clock()
            self.repo.set_setting("scheduling_refused_at", now.isoformat())
            self.repo.release(i["publication_id"], i["episode_id"], now, f"scheduling refused: {redact(e)[:300]}", retry_at=when, count=False)
            return {"action": "scheduling_refused", "reason": f"Facebook refused to schedule, so the Reel is posted directly at its slot. {redact(e)[:200]}"}
        except FactoryError as e:
            return self._not_live(i, e)
        self.repo.publication_state(i["publication_id"], "scheduled", self.clock())
        if thumb:
            self.meta.set_thumbnail(vid, thumb)
        return {"action": "scheduled", "reason": "", "video_id": vid, "scheduled_for": when.isoformat()}

    def cancel(self, episode_id=None, story_id=None, reason="cancelled by the administrator") -> list[dict]:
        """Takes planned Reels back from Facebook. The item is freed only after Facebook confirms that the video is gone."""
        out = []
        for i in self.repo.planned(self.meta.page_id, episode_id, story_id):
            now, vid, r = self.clock(), i["fb_video_id"], None
            try:
                st = self.meta.status(vid)["state"]
                if st == "published":                       # never delete a Reel that people can already see
                    r = {**self._live(i, vid, at=i["scheduled_for"]), "action": "already_live"}
                elif i["scheduled_for"] - now < TOO_LATE:
                    r = {"action": "kept", "reason": "it is too close to its publication time to cancel safely"}
                else:
                    self.meta.delete(vid)
                    if any(self.meta.gone(vid) or self.sleep(5) for _ in range(4)):
                        self.repo.release(i["publication_id"], i["episode_id"], now, reason, retry_at=now, count=False)
                        r = {"action": "cancelled", "reason": reason}
                    else:
                        r = {"action": "kept", "reason": "Facebook did not confirm the cancellation"}
            except FactoryError as e:
                r = {"action": "kept", "reason": redact(e)[:300]}
            if r["action"] == "kept":
                self.notify.send("publish_failed", f"{label(i)}\nStill planned on Facebook for {i['scheduled_for']:%Y-%m-%d %H:%M} UTC. {r['reason']}")
            out.append({"episode_id": str(i["episode_id"]), **r})
        return out

    def _cover(self, i, folder) -> Path | None:
        if not i["thumb_path"]:
            return None
        try:
            self.storage.download(i["thumb_path"], Path(folder) / "cover.jpg")
            return Path(folder) / "cover.jpg"
        except FactoryError:
            return None

    def _await(self, i, vid, thumb=None) -> dict:
        waited = 0
        while True:
            try:
                st = self.meta.status(vid)
            except FactoryError as e:
                st = {"state": "unknown", "error": str(e)}
            if st["state"] == "published":
                return self._live(i, vid, thumb)
            if st["state"] == "error":
                return self._not_live(i, TransientError(f"Meta rejected the video: {st['error']}"))
            if waited >= self.poll_seconds:
                return {"action": "processing", "reason": "sent to Facebook, confirmation follows in the next run", "video_id": vid}
            self.sleep(15)
            waited += 15

    def _live(self, i, vid, thumb=None, at=None) -> dict:
        now = self.clock()
        self.repo.mark_published(i["publication_id"], min(at or now, now))      # recorded first: everything after this is decoration
        url = self.meta.permalink(vid)
        self.repo.q("update publishing_history set permalink=%s where id=%s", url, i["publication_id"])
        if thumb:
            self.meta.set_thumbnail(vid, thumb)
        self.notify.send("published", f"{label(i)}\n{url}")
        self._target_check(now)
        return {"action": "published", "reason": "", "video_id": vid, "permalink": url}

    def _target_check(self, now):
        times, first = self.repo.publication_times(self.meta.page_id, now)
        tz = ZoneInfo(self.cfg["publishing.timezone"])
        today = now.astimezone(tz).date()
        n = sum(t.astimezone(tz).date() == today for t in times)
        if n == publishing_scheduler.allowance(self.cfg, today, first.astimezone(tz).date() if first else None):
            self.notify.send("target_reached", f"{n} Reels published today.")

    def _not_live(self, i, e) -> dict:
        """The Reel is certainly not on the Page: free the item and decide when to try again."""
        now, msg = self.clock(), redact(e)[:500]
        if isinstance(e, PublishingBlocked):
            self.repo.release(i["publication_id"], i["episode_id"], now, msg, retry_at=now + timedelta(hours=48), count=False)
            return self._pause(e)
        if isinstance(e, (AuthError, QuotaError)):           # not this Reel's fault: does not use up an attempt
            self.repo.release(i["publication_id"], i["episode_id"], now, msg, retry_at=now + timedelta(hours=1), count=False)
            event = "auth" if isinstance(e, AuthError) else "quota"
            self.notify.send(event, msg)
            return {"action": f"{event}_error", "reason": msg}
        n = i["retry_count"] + 1
        again = e.retryable and n < MAX_ATTEMPTS
        self.repo.release(i["publication_id"], i["episode_id"], now, msg,
                          retry_at=now + timedelta(minutes=15 * 2 ** (n - 1)) if again else None)
        self.notify.send("publish_failed", f"{label(i)}\n{msg}\n" + (f"Will try again (attempt {n} of {MAX_ATTEMPTS})." if again else "Gave up. Needs your attention."))
        return {"action": "retry_later" if again else "failed", "reason": msg}

    # ---- recovery ----------------------------------------------------------
    def reconcile(self) -> list[dict]:
        """Settle publications an earlier run left open, before anything new is posted."""
        out = []
        for i in self.repo.in_flight(self.meta.page_id):
            now = self.clock()
            stale, planned = now - i["updated_at"] > STALE, i["scheduled_for"]
            if i["state"] in ("started", "uploaded"):         # finish was never called, so nothing is live
                if stale:
                    out.append({"episode_id": str(i["episode_id"]), **self._not_live(i, TransientError("an earlier run stopped before publishing"))})
                continue
            try:
                st = self.meta.status(i["fb_video_id"])
            except (AuthError, PublishingBlocked):
                raise
            except FactoryError as e:
                st = {"state": "unknown", "error": redact(e)}
            r = {"action": "waiting", "reason": st["state"]}
            if st["state"] == "published":
                with tempfile.TemporaryDirectory() as d:
                    r = self._live(i, i["fb_video_id"], None if i["state"] == "scheduled" else self._cover(i, d), at=planned)
            elif st["state"] == "error":
                r = self._not_live(i, TransientError(f"Meta rejected the video: {st['error']}"))
            elif planned and now < planned + GRACE:                # its time has not come: nothing to repair
                if st["state"] == "scheduled" and i["state"] != "scheduled":
                    self.repo.publication_state(i["publication_id"], "scheduled", now)
                r = {"action": "scheduled" if st["state"] == "scheduled" else "waiting", "reason": f"planned for {planned:%Y-%m-%d %H:%M} UTC"}
            elif now - max(i["started_at"], planned or i["started_at"]) > UNKNOWN_LIMIT:
                msg = f"Facebook never confirmed video {i['fb_video_id']}. Check the Page, then mark it as published or not published."
                self.repo.release(i["publication_id"], i["episode_id"], now, msg, retry_at=None, count=False, video_state="needs_review")
                self.notify.send("publish_failed", f"{label(i)}\n{msg}")
                r = {"action": "needs_review", "reason": msg}
            elif (st["state"] == "not_published" or planned and st["state"] == "scheduled") and (stale or i["state"] == "scheduled") \
                    and not self._paused_until() and not (planned and self._mode() == "queue_only"):
                # The publish request got lost. Repeating it for the SAME video id cannot create a second Reel.
                self.repo.publication_state(i["publication_id"], "finishing", now)
                try:
                    self.meta.finish(i["fb_video_id"], i["caption"])
                    r = {"action": "finish_repeated", "reason": ""}
                except (AuthError, PublishingBlocked):
                    raise
                except FactoryError as e:
                    r = {"action": "waiting", "reason": redact(e)[:200]}
            out.append({"episode_id": str(i["episode_id"]), **r})
        return out

    # ---- pause ---------------------------------------------------------------
    def _paused_until(self):
        v = self.repo.get_setting("publishing_paused_until")
        t = datetime.fromisoformat(v) if v else None
        return t if t and t > self.clock() else None

    def _pause(self, e) -> dict:
        until = self.clock() + timedelta(hours=48)
        self.repo.set_setting("publishing_paused_until", until.isoformat())
        self.repo.set_setting("publishing_blocked_until", until.isoformat())
        self.notify.send("blocked", f"{redact(e)[:400]}\nAll publishing is paused until {until:%Y-%m-%d %H:%M} UTC.")
        return {"action": "blocked", "reason": redact(e)[:400]}


def cleanup(repo, cfg, storage, clock=utcnow) -> int:
    """Free storage: published and rejected media is deleted after keep_media_days. Database history stays forever."""
    now, n = clock(), 0
    for v in repo.purgeable_media(now - timedelta(days=cfg["publishing.keep_media_days"])):
        try:
            storage.delete([p for p in [v["storage_path"], v["thumb_path"], *(v["scenes"] or [])] if p])
        except FactoryError as e:
            log.warning("cleanup skipped one item: %s", redact(e)[:160])
            continue
        repo.mark_purged(v["episode_id"], now)
        n += 1
    people, scenes = repo.leftover_media(now - timedelta(days=cfg["publishing.keep_media_days"]))
    paths = [r["path"] for r in people + scenes]
    try:
        for k in range(0, len(paths), 100):
            storage.delete(paths[k:k + 100])
        if paths:
            repo.forget_media([r["id"] for r in people], [r["id"] for r in scenes])
    except FactoryError as e:
        log.warning("cleanup of portraits skipped: %s", redact(e)[:160])
    return n
