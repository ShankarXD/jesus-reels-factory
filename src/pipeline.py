"""From an empty queue to a finished, checked Reel."""
import hashlib
import logging
import random
import shutil
import time

from .ai import caption_generator, continuity_engine, research
from .ai.story_engine import StoryEngine
from .analytics import performance_analyzer
from .errors import AuthError, ContentRejected, FactoryError, QuotaError
from .quality import duplicate_detector, video_validator
from .scheduler import queue_manager, rotation_engine
from .video import audio_library, renderer, subtitle_generator, voice_generator

log = logging.getLogger("pipeline")


class Pipeline:
    def __init__(self, repo, cfg, http, llm, storage, scenes, notifier):
        self.repo, self.cfg, self.http, self.storage, self.scenes, self.notify = repo, cfg, http, storage, scenes, notifier
        self.writer = StoryEngine(llm, cfg)
        self.rng = random.Random()

    # ---- one workflow run --------------------------------------------------
    def run(self, count: int | None = None, kind: str | None = None) -> dict:
        lock = self.repo.acquire("generate", self.cfg["queue.run_minutes"] + 60)
        if not lock:
            return {"made": 0, "stopped": "another run is already generating"}
        start, made, errors, stop = time.time(), 0, 0, "queue is full"
        try:
            want = count or min(self.cfg["queue.max_per_run"], queue_manager.missing(self.repo, self.cfg))
            while made < want:
                if (time.time() - start) / 60 > self.cfg["queue.run_minutes"]:
                    stop = "time limit for this run"
                    break
                try:
                    made, stop = made + self.make_one(kind), "done"
                except QuotaError as e:
                    stop = str(e)
                    self.notify.send("quota", f"Generation paused: {e}")
                    break
                except AuthError as e:
                    self.notify.send("auth", str(e))
                    raise
                except FactoryError as e:
                    errors += 1
                    log.error("episode attempt failed: %s", e)
                    if errors >= 3:
                        stop = f"three failures in a row, last: {e}"
                        break
        finally:
            self.repo.release_lock("generate", lock)
        return {"made": made, "failed_attempts": errors, "stopped": stop, "waiting": self.repo.backlog()}

    def make_one(self, kind=None) -> int:
        todo = self.repo.resumable()
        eid = todo["id"] if todo else self.start_next(kind)
        try:
            if self.repo.episode(eid)["script"] is None:
                self.write_part(eid)
            self.render(eid)
            return 1
        except QuotaError as e:                 # nobody's fault: wait without using up an attempt
            self.repo.episode_failed(eid, str(e), count=False, wait_minutes=60)
            raise
        except AuthError:
            raise
        except Exception as e:
            status = self.repo.episode_failed(eid, f"{type(e).__name__}: {e}", count=True)
            if status == "failed":
                ep = self.repo.episode(eid)
                self.notify.send("render_failed", f"Gave up on \"{ep['title'] or ep['series_title']}\" part {ep['number']} after several tries: {e}")
            if isinstance(e, FactoryError):
                raise
            log.exception("unexpected error")
            raise FactoryError(f"{type(e).__name__}: {e}") from e

    # ---- choosing and writing ------------------------------------------------
    def add_jesus(self, story_id, look: dict, doing=""):
        """Each story has its own Jesus design; every part of a series keeps the same one."""
        base = self.cfg.style["jesus"]
        design = self.cfg.looks["jesus"].get(look.get("jesus"), base)
        self.repo.add_character(story_id, {"key": "jesus", "name": "Jesus", "role": "quiet companion", "relationships": doing, "personality": base["personality"], **design})

    def notes(self) -> str:
        if self.cfg["research.provider"] == "none":
            return ""
        saved = self.repo.get_setting("trend_notes") or {}
        if time.time() - saved.get("at", 0) > 7 * 86400:
            saved = {"at": time.time(), "text": research.trend_notes(self.cfg, self.http)}
            self.repo.set_setting("trend_notes", saved)
        return f"\nLoose inspiration about current audience mood (do not copy anything): {saved['text']}" if saved.get("text") else ""

    def start_next(self, force=None) -> str:
        c, repo = self.cfg, self.repo
        active = repo.active_series(c["publishing.timezone"])
        d = rotation_engine.decide(repo.slot_position(), c["rotation.pattern"], active, max_active=c["rotation.max_active_series"],
                                   max_parts_per_day=c["rotation.max_parts_per_series_per_day"], force=force)
        log.info("next: %s (%s)", d.action, d.reason)
        if d.action == "continue":
            s = next(x for x in active if x["id"] == d.story_id)
            n = s["last_number"] + 1
            return repo.add_episode(d.story_id, n, n == s["planned_parts"])
        recent = repo.recent_stories()
        kind = "series" if d.action == "new_series" else "standalone"
        idea = rotation_engine.choose_idea(kind, c.matrix, c.bank, repo.used_seeds(), recent, repo.standalone_count(), c["rotation.standalone_categories"],
                                           self.rng, performance_analyzer.weights(repo))
        idea["look"] = look = rotation_engine.choose_look(c.looks, recent, self.rng)
        titles = [f"{r['title']}: {r['premise'][:120]}" for r in recent[:40]]
        if kind == "series":
            plan = self.writer.plan_series(idea, idea.get("parts") or self.rng.choice(c["rotation.series_parts"]), titles, self.notes())
            if hit := duplicate_detector.too_similar(plan["premise"], [r["premise"] for r in recent]):
                raise ContentRejected(f"series idea repeats an earlier one: {hit[:80]}")
            sid = repo.add_series(idea, plan, continuity_engine.new_bible(plan))
            self.add_jesus(sid, look, idea.get("jesus_as", ""))
            return repo.add_episode(sid, 1, False)
        script = self.writer.write(kind=kind, idea=idea, recent=titles, recent_hooks=repo.recent_texts("hook", 60),
                                   recent_captions=repo.recent_texts("caption"), notes=self.notes())
        if not idea.get("scripture_ref") and (hit := duplicate_detector.too_similar(script["summary"], repo.recent_texts("summary", 250))):
            raise ContentRejected(f"story repeats an earlier one: {hit[:80]}")
        sid = repo.add_story("standalone", idea, script["title"], script["summary"], plan={"tone": idea.get("tone")})
        self.add_jesus(sid, look, idea.get("jesus_as", ""))
        for ch in script["new_characters"]:
            repo.add_character(sid, ch)
        eid = repo.add_episode(sid, 1, True)
        self._save(eid, script, None)
        return eid

    def write_part(self, eid):
        repo, ep = self.repo, self.repo.episode(eid)
        bible, n = repo.bible(ep["story_id"]), ep["number"]
        script = self.writer.write(kind="series", idea={}, bible=bible, characters=repo.characters(ep["story_id"]), number=n, total=ep["planned_parts"],
                                   recent_hooks=repo.recent_texts("hook", 60), recent_captions=repo.recent_texts("caption"))
        for ch in script["new_characters"]:
            repo.add_character(ep["story_id"], ch)
        self._save(eid, script, continuity_engine.merge(bible, n, script))

    def _save(self, eid, script, bible):
        ep = self.repo.episode(eid)
        caption = caption_generator.build(kind=ep["kind"], series_title=ep["series_title"], number=ep["number"], total=ep["planned_parts"], is_final=ep["is_final"],
                                          text=script["caption"], lesson=script["lesson"], question=script["question"], hashtags=script["hashtags"], scripture_ref=ep["scripture_ref"])
        self.repo.save_script(eid, script, caption, bible)
        self.notify.send("new_story", f"New story: {self.label(self.repo.episode(eid))}")

    @staticmethod
    def label(ep) -> str:
        return ep["title"] if ep["kind"] == "standalone" else f"{ep['series_title']} - " + ("Final Part" if ep["is_final"] else f"Part {ep['number']}")

    # ---- rendering --------------------------------------------------------------
    def render(self, eid):
        repo, cfg, t0 = self.repo, self.cfg, time.time()
        ep = repo.episode(eid)
        script, scenes = ep["script"], ep["script"]["scenes"]
        work = cfg.work_dir / str(eid)
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True)
        try:
            chars = repo.characters(ep["story_id"])
            cast = {c["key"]: c for c in chars}
            used = {k for s in scenes for k in s["characters"]}
            locations = {x["key"]: x["description"] for x in script["new_locations"]} | repo.bible(ep["story_id"]).get("locations", {})
            voices = {"narrator": "narrator"} | {k: c["voice"] if k == "jesus" else f"{c['voice']}:{int(hashlib.sha256(str(c['id']).encode()).hexdigest()[:6], 16)}" for k, c in cast.items()}
            tl = voice_generator.build_timeline(cfg, self.http, scenes, voices, work)
            style, cap = cfg.style_for(ep["look"]), cfg.caption_style(ep["look"])
            refs = self.scenes.ensure_references([c for c in chars if c["key"] in used], work, style)
            clips, pictures, reused = self.scenes.make(str(eid), scenes, cast, locations, refs, tl, work, style)
            series = ep["kind"] == "series"
            opening = f"{ep['series_title']} \u00b7 " + ("Final Part" if ep["is_final"] else f"Part {ep['number']}") if series else None
            ass = subtitle_generator.write_ass(cfg, tl, work / "captions.ass", opening, "To be continued" if series and not ep["is_final"] else None,
                                               script["cover_text"], cap)
            seed = int(str(eid).replace("-", "")[:8], 16)
            mix = audio_library.build_mix(cfg, tl, scenes, seed, work / "mix.wav")
            video = renderer.render(cfg, clips, tl, ass, mix, work / "final.mp4")
            qc = video_validator.validate(cfg, video, tl, len(scenes), reused)
            thumb = renderer.thumbnail(cfg, pictures[0], script["cover_text"] + (f" \u00b7 Part {ep['number']}" if series else ""), work / "thumb.jpg", cap)
            sha = duplicate_detector.sha256(video)
            base = f"episodes/{eid}"
            path, tpath = self.storage.upload(video, f"{base}/final.mp4"), self.storage.upload(thumb, f"{base}/thumb.jpg")
            repo.save_video(eid, path=path, thumb=tpath, sha=sha, qc=qc, size=video.stat().st_size, queue_status=queue_manager.entry_status(repo, cfg))
            try:
                self.storage.delete([r["image_path"] for r in repo.scenes(eid).values() if r["image_path"]])   # keep the free storage plan small
            except FactoryError as e:           # the Reel is already queued: this must not count as a failure
                log.warning("scene pictures not deleted yet: %s", str(e)[:160])
            self.notify.send("rendered", f"Video ready: {self.label(ep)} ({qc['duration']:.0f}s, made in {(time.time() - t0) / 60:.0f} min)")
        finally:
            if not cfg.env("KEEP_WORK"):
                shutil.rmtree(work, ignore_errors=True)
