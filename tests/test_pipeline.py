"""The whole loop on a real database: write -> render -> queue -> publish, for simulated days. Only drawing and voices are stubbed."""
import copy
import itertools
import json
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from src import pipeline as pl
from src.ai.schemas import EpisodeScript, Review, SeriesPlan
from src.config import Config
from src.database.repository import Repo
from src.errors import QuotaError, TransientError
from src.publishing.publisher import Publisher
from src.storage import LocalStorage

TIMES = {"publishing.slots": ["07:00", "10:00", "12:30", "15:30", "18:30", "21:00"], "publishing.daily_target": 6, "publishing.min_gap_minutes": 70}   # the rules are tested on a fixed timetable, whatever settings.yaml says

SAMPLE = json.loads((Path(__file__).parent / "fixtures/sample_episode.json").read_text())
RNG = random.Random(1)
BANK = {k: [dict(id=f'{k}-{i}', who='w', where='p', problem='x', jesus_as='j', turn='t', theme='th', tone='funny' if i % 2 else 'tender', parts=4, cliffhangers=[]) for i in range(40)]
        for k in ('standalone_family', 'standalone_work', 'series_a', 'series_b')} | {'passages': [dict(id=f'g{i}', title='T', ref=f'Luke {i + 1}:1-5', listener='l', angle='a') for i in range(20)]}


class LLM:
    """Answers with valid, always different stories."""
    n = itertools.count()

    def structured(self, schema, system, prompt, role="writer"):
        i = next(self.n)
        tag = " ".join("".join(RNG.choices("abcdefghijklmnoprtuvw", k=7)) for _ in range(8))
        if schema is Review:
            return Review(**{f: [] if f == "issues" else 9 for f in Review.model_fields})
        if schema is SeriesPlan:
            parts = int(prompt.split("exactly ")[1].split()[0])
            return SeriesPlan(title=f"Series {i}", premise=tag, moral="m", characters=SAMPLE["new_characters"], locations=SAMPLE["new_locations"],
                              parts=[{"title": f"p{k}", "outline": "o", "ending": "e"} for k in range(parts)])
        s = copy.deepcopy(SAMPLE)
        s.update(title=f"Story {i}", summary=tag, caption=f"Words {tag}", hooks=[f"I sold my father's last car number {i}."] * 3)
        s["new_characters"][0]["visual_dna"] = f"REDRAWN {i} " + s["new_characters"][0]["visual_dna"]
        return EpisodeScript.model_validate(s)


class Notes(list):
    def send(self, event, text=""):
        self.append(event)


class Meta:
    page_id = "1"

    def __init__(self):
        self.live, self.n = [], itertools.count(1)

    def start_reel(self): return str(next(self.n))
    def upload(self, vid, path, offset=0): pass
    def finish(self, vid, caption): self.live.append(caption)
    def status(self, vid): return {"state": "published", "uploaded": 0, "error": ""}
    def permalink(self, vid): return f"https://www.facebook.com/reel/{vid}"
    def set_thumbnail(self, *a): return True


class Scenes:
    fail = None

    def ensure_references(self, chars, work, style=None): return {}

    def make(self, eid, scenes, cast, locations, refs, tl, work, style=None):
        if self.fail:
            raise self.fail
        assert set(k for s in scenes for k in s["characters"]) <= set(cast) and all(s["location"] in locations for s in scenes)
        return [], [work / "p.jpg"], 0


@pytest.fixture
def world(dsn, tmp_path, monkeypatch):
    monkeypatch.setenv("WORK_DIR", str(tmp_path / "w"))
    repo = Repo(dsn)
    repo.q("truncate stories, characters, settings, api_logs, publishing_schedule cascade")
    count = itertools.count()

    def write(cfg, *a):
        a[-1].write_bytes(f"video {next(count)}".encode())
        return a[-1]
    monkeypatch.setattr(pl.voice_generator, "build_timeline", lambda *a: None)
    monkeypatch.setattr(pl.subtitle_generator, "write_ass", lambda *a: None)
    for mod, fn in ((pl.audio_library, "build_mix"), (pl.renderer, "render")):
        monkeypatch.setattr(mod, fn, write)
    monkeypatch.setattr(pl.renderer, "thumbnail", lambda cfg, im, t, out, style: write(cfg, out))
    monkeypatch.setattr(pl.video_validator, "validate", lambda *a: {"duration": 50.0, "width": 1080, "height": 1920})
    cfg, notes, store = Config({**TIMES, "story.max_revisions": 0, "publishing.warmup": []}), Notes(), LocalStorage(tmp_path / "store")
    cfg.bank = BANK
    p = pl.Pipeline(repo, cfg, None, LLM(), store, Scenes(), notes)
    return repo, cfg, p, notes, store


def test_two_weeks_unattended(world):
    repo, cfg, p, notes, store = world
    meta, clock = Meta(), {"t": datetime(2027, 1, 4, 5, 0, tzinfo=UTC)}
    pub = Publisher(repo, cfg, meta, store, notes, clock=lambda: clock["t"], sleep=lambda s: None)
    for _ in range(14 * 24 * 2):                       # wakes every 30 minutes for 14 days
        if clock["t"].hour % 4 == 0 and clock["t"].minute == 0:
            p.run()
            repo.q("update episodes set created_at = created_at - interval '4 hours'")   # let 'today' move on for the rotation
        pub.run()
        clock["t"] += timedelta(minutes=30)
    rows = repo.q("""select e.number, e.is_final, s.kind, s.id sid, s.planned_parts, h.published_at from publishing_history h
                     join episodes e on e.id=h.episode_id join stories s on s.id=e.story_id where h.state='published' order by h.published_at""")
    assert 80 <= len(rows) <= 84 and len(meta.live) == len(rows) == len(set(meta.live))
    seen = {}
    for r in rows:
        assert r["number"] == seen.get(r["sid"], 0) + 1, "a part was published out of order"
        seen[r["sid"]] = r["number"]
    assert 0.4 < sum(r["kind"] == "standalone" for r in rows) / len(rows) < 0.6
    assert repo.one("select count(*) n from stories where kind='series' and status='completed'")["n"] >= 5
    assert repo.one("select count(*) n from stories where kind='series' and status='active'")["n"] <= 4       # 2 being written + finished ones still in the queue
    assert repo.backlog() <= cfg["queue.target_ready"] + 1
    looks = {c["visual_dna"] for c in repo.q("select visual_dna from characters c join stories s on s.id=c.story_id where s.kind='series'  and c.key=%s", SAMPLE["new_characters"][0]["key"])}
    assert repo.one("select count(*) n, count(seed_id) s, count(distinct seed_id) d from stories") == {"n": (n := len(repo.used_seeds())), "s": n, "d": n}
    designs = [r["look"] for r in repo.q("select look from stories order by created_at")]
    assert all(a["style"] != b["style"] and a["jesus"] != b["jesus"] for a, b in zip(designs, designs[1:], strict=False))
    assert looks == {SAMPLE["new_characters"][0]["visual_dna"]}, "a later script changed a character's looks"


def test_quota_pauses_without_using_attempts_and_resumes_the_same_story(world):
    repo, cfg, p, notes, _ = world
    p.scenes.fail = QuotaError("pictures used up")
    r = p.run(count=2)
    ep = repo.one("select * from episodes")
    assert r["made"] == 0 and ep["status"] == "scripted" and ep["retry_count"] == 0 and notes.count("quota") == 1
    p.scenes.fail = None
    assert p.run(count=1)["made"] == 1 and repo.one("select count(*) n from episodes")["n"] == 2      # the paused one still waits its hour
    repo.q("update episodes set next_attempt_at=now()")
    p.run(count=1)
    assert repo.one("select count(*) n from episodes where status='rendered'")["n"] == 2 and repo.one("select count(*) n from episodes")["n"] == 2


def test_a_story_that_keeps_failing_is_parked_and_can_be_retried(world):
    repo, _, p, notes, _ = world
    p.scenes.fail = TransientError("boom")
    for _ in range(4):
        p.run(count=1, kind="series")
        repo.q("update episodes set next_attempt_at=now()")
    assert "render_failed" in notes
    eid = repo.one("select id from episodes where status='failed'")["id"]
    p.scenes.fail = None
    repo.reset_failed(eid)
    p.run(count=1)
    assert repo.episode(eid)["status"] == "rendered"


def test_modes_decide_the_queue_state_and_one_run_at_a_time(world):
    repo, _, p, _, _ = world
    for mode, state in (("approval", "awaiting_approval"), ("queue_only", "held"), ("auto", "ready")):
        repo.set_setting("publish_mode", mode)
        p.run(count=1)
        assert repo.one("select status from content_queue order by id desc limit 1")["status"] == state
    assert repo.approve() == 3               # also a ready one: without approval it would be stuck after a switch to approval mode
    lock = repo.acquire("generate", 5)
    assert p.run(count=1)["made"] == 0
    repo.release_lock("generate", lock)
    assert p.run(count=1)["made"] == 1
