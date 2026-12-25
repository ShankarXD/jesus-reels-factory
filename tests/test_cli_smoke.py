"""The real commands from an empty database to a published Reel. Only the internet and the voice model are simulated."""
import base64
import copy
import json
import logging
import os
import subprocess
import sys
import uuid
from pathlib import Path

import httpx
import numpy as np
import pytest
from test_publishing import TOKEN, Graph

from src import cli
from src.config import Config
from src.database.repository import Repo
from src.http import Http
from src.video import depth_motion, models_download, renderer, voice_generator
from src.video.video_provider import MockImages

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = json.loads((ROOT / "tests/fixtures/sample_episode.json").read_text())
KEYS = [c["key"] for c in SAMPLE["new_characters"]] + ["jesus"]
SECRETS = {"META_PAGE_ACCESS_TOKEN": TOKEN, "GEMINI_API_KEY": "gem-secret-key", "CLOUDFLARE_API_TOKEN": "cf-secret-token",
           "SUPABASE_SERVICE_ROLE_KEY": "supa-secret-key", "TELEGRAM_BOT_TOKEN": "123456:tele-secret"}
FAST = {"render.fps": 24, "story.duration": [5, 25], "story.hard_duration": [4, 30], "publishing.warmup": []}


class Internet:
    """Every outside service the factory talks to."""

    def __init__(self, tmp: Path):
        self.graph, self.files, self.calls, self.telegram, self.n, self.tmp = Graph(), {}, [], [], 0, tmp

    def __call__(self, r: httpx.Request):
        host, path = r.url.host, r.url.path
        assert not any(s in str(r.url) for k, s in SECRETS.items() if k != "TELEGRAM_BOT_TOKEN"), "a secret travelled in a URL"
        if host in ("graph.facebook.com", "rupload.facebook.com"):
            return self.graph(r)
        if host == "api.telegram.org":
            self.telegram.append(json.loads(r.content)["text"])
            return httpx.Response(200, json={"ok": True})
        if host == "x.supabase.co":
            return self.supabase(r, path)
        if host == "api.cloudflare.com":
            self.calls.append("image" if "/ai/run/" in path else "check")
            out = MockImages().generate(str(len(self.calls)), [], self.tmp / "cf.jpg")
            return httpx.Response(200, json={"result": {"image": base64.b64encode(out.read_bytes()).decode()}, "success": True})
        assert host == "generativelanguage.googleapis.com", host
        if path.endswith("/interactions"):
            self.calls.append("tts")
            return httpx.Response(429, json={"error": {"message": "quota"}})
        if r.method == "GET":
            return httpx.Response(200, json={"models": []})
        body = json.loads(r.content)
        d = self.gemini(list(body["generationConfig"]["responseFormat"]["text"]["schema"]["properties"]), body["contents"][0]["parts"])
        return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(d)}]}}]})

    def supabase(self, r, path):
        if path.endswith("/bucket"):
            return httpx.Response(200, json={})
        if r.method == "DELETE":
            for p in json.loads(r.content)["prefixes"]:
                self.files.pop(p, None)
            return httpx.Response(200, json=[])
        key = path.split("/media/", 1)[1]
        if r.method == "POST":
            self.files[key] = r.content
            return httpx.Response(200, json={})
        return httpx.Response(200, content=self.files[key]) if key in self.files else httpx.Response(400, json={"statusCode": "404", "message": "not found"})

    def gemini(self, fields, parts):
        self.n += 1
        words = " ".join("".join(chr(97 + b % 26) for b in uuid.uuid4().bytes[:7]) for _ in range(8))
        if "story_score" in fields:
            self.calls.append("review")
            return {f: [] if f == "issues" else 9 for f in fields}
        if "pictures" in fields:
            self.calls.append("vision")
            assert sum("inlineData" in p for p in parts) == len(parts) - 1 > 0

            def p(x, y):
                return {"x": x, "y": y}
            return {"pictures": [{"index": i, "faces": [{"character": who, "mouth_left": p(440, 500), "mouth_right": p(560, 500), "mouth_center": p(500, 500), "chin": p(500, 560),
                                  "left_eye_top_left": p(410, 390), "left_eye_bottom_right": p(460, 420), "right_eye_top_left": p(540, 390), "right_eye_bottom_right": p(590, 420),
                                  "head_top_left": p(330, 250), "head_bottom_right": p(670, 580), "confidence": 9} for who in KEYS]} for i in range(len(parts) - 1)]}
        if "premise" in fields:
            n = int(parts[-1]["text"].split("exactly ")[1].split()[0])
            return {"title": "The Last Bus", "premise": words, "moral": "m", "characters": SAMPLE["new_characters"], "locations": SAMPLE["new_locations"],
                    "parts": [{"title": f"p{k}", "outline": "o", "ending": "e"} for k in range(n)]}
        self.calls.append("write")
        s = copy.deepcopy(SAMPLE)
        s.update(title=f"Story {self.n}", summary=words, caption=f"Words {words}", hooks=[f"I sold my father's last car number {self.n}."] * 3)
        return s


def quick_voice(self, text, voice, slot, emotion):
    t = np.arange(int(24000 * max(.3, .09 * len(text.split())))) / 24000
    return (np.sin(2 * np.pi * 180 * t) * .15 * (1 + np.sin(2 * np.pi * 5 * t))).astype(np.float32), 24000, None


@pytest.fixture
def factory(tmp_path, monkeypatch):
    """An EMPTY database: `bootstrap` has to work on the very first run."""
    base = os.environ.get("TEST_DATABASE_URL")
    if not base:
        pytest.skip("TEST_DATABASE_URL is not set")
    import psycopg
    from psycopg.conninfo import make_conninfo
    name = f"factory_smoke_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(base, autocommit=True) as c:
        c.execute(f'create database "{name}"')
    env = SECRETS | {"DATABASE_URL": make_conninfo(base, dbname=name), "SUPABASE_URL": "https://x.supabase.co", "CLOUDFLARE_ACCOUNT_ID": "acc", "META_PAGE_ID": "PAGE",
                     "TELEGRAM_CHAT_ID": "1", "WORK_DIR": str(tmp_path / "work"), "MODEL_DIR": str(tmp_path / "models")}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    net = Internet(tmp_path)
    monkeypatch.setattr(cli, "Config", lambda: Config(FAST))
    monkeypatch.setattr(cli, "Http", lambda sink: Http(sink, transport=httpx.MockTransport(net), sleep=lambda s: None))
    monkeypatch.setattr(models_download, "ensure", lambda *a: None)
    monkeypatch.setattr(voice_generator.KokoroVoice, "speak", quick_voice)
    yield net, Repo(env["DATABASE_URL"])
    logging.basicConfig(handlers=[logging.NullHandler()], force=True)
    with psycopg.connect(base, autocommit=True) as c:
        c.execute(f'drop database "{name}" with (force)')


def test_first_run_to_published_reels(factory, capsys, monkeypatch):
    net, repo = factory
    out = []

    def run(*args):
        code = cli.main(list(args))
        cap = capsys.readouterr()
        out.append(cap.out + cap.err)
        assert not [s for s in SECRETS.values() if s in out[-1]], "a secret reached the public log"
        return code, out[-1]

    code, text = run("bootstrap")
    assert code == 0 and text.count("OK ") == 5 and "FAIL" not in text, text
    assert run("bootstrap")[0] == 0 and "nothing new" in out[-1]
    assert run("publish")[0] == 0

    camera, clips = depth_motion.render_clip, []

    def some_clips(cfg, image, out, duration, *a, **k):
        """The real camera with talking faces for two scenes and a quick stand-in for the rest, so the test stays short."""
        clips.append(out)
        if len(clips) in (1, 2):
            return camera(cfg, image, out, duration, *a, **k)
        renderer.ffmpeg("-f", "lavfi", "-i", f"testsrc2=s=1080x1920:r=24:d={duration:.3f}", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", out)
    monkeypatch.setattr(depth_motion, "render_clip", some_clips)

    # one Reel made for real: free voice after the Gemini voice quota is gone, pictures, faces, camera, captions, music, quality control
    code, text = run("generate", "--count", "1", "--kind", "standalone")
    assert code == 0 and '"made": 1' in text, text
    assert net.calls.count("vision") == 2 and net.calls.count("tts") == len(Config()["voice.gemini_models"])
    v = repo.one("select * from generated_videos")
    assert v["qc"]["voice"] == "kokoro" and v["storage_path"] in net.files and v["thumb_path"] in net.files
    assert repo.one("select count(*) n from generated_scenes where motion_provider='talking'")["n"] >= 2
    assert not [f for f in net.files if "/s0" in f], "scene pictures must not stay in the free storage"
    assert run("status")[0] == 0 and "waiting: 1" in out[-1]

    code, text = run("publish", "--force")
    assert code == 0 and '"action": "published"' in text and net.graph.live == 1 and net.graph.calls.count("thumb") == 1

    # two parts of a series
    code, text = run("generate", "--count", "2", "--kind", "series")
    assert code == 0 and '"made": 2' in text, text
    assert [r["number"] for r in repo.q("select e.number from episodes e join stories s on s.id=e.story_id where s.kind='series' order by e.created_at")] == [1, 2]
    second = repo.one("select id from episodes where number=2")["id"]
    assert run("publish", "--force", "--episode", str(second))[0] == 0 and net.graph.live == 1, "part 2 went out before part 1"
    for live in (2, 3, 3):
        assert run("publish", "--force")[0] == 0 and net.graph.live == live
    assert [r["number"] for r in repo.q("select e.number from publishing_history h join episodes e on e.id=h.episode_id order by h.id")] == [1, 1, 2]

    repo.q("update publishing_history set published_at=published_at - interval '3 days'")
    repo.q("update stories set completed_at=completed_at - interval '3 days'")
    code, text = run("recover")
    assert code == 0 and '"facebook": "ok"' in text and '"cleanup": 3' in text and '"saved": 3' in text, text
    left = {f for f in net.files}
    active = {r["reference_path"] for r in repo.q("select reference_path from characters c join stories s on s.id=c.story_id where s.status='active' and reference_path is not null")}
    assert left == active, "only the portraits of the running series may stay in storage"
    assert run("recover")[0] == 0 and '"saved": 0' in out[-1]                 # numbers are taken once a day
    assert net.telegram and not any(s in t for t in net.telegram for s in SECRETS.values())
    assert not list((Path(os.environ["WORK_DIR"])).iterdir())


def test_a_wrong_key_is_reported_and_leaks_nothing(factory, capsys, monkeypatch):
    net, repo = factory
    cli.main(["migrate"])
    monkeypatch.setattr(net, "gemini", None)
    monkeypatch.setattr(cli, "Http", lambda sink: Http(sink, sleep=lambda s: None, transport=httpx.MockTransport(
        lambda r: httpx.Response(400, json={"error": {"message": "API key not valid. Please pass a valid API key.", "details": [{"reason": "API_KEY_INVALID"}]}})
        if "googleapis" in r.url.host else net(r))))
    assert cli.main(["generate", "--count", "1"]) == 1
    assert any("permission problem" in t for t in net.telegram)
    for bad in ("postgresql://postgres.abc:p%zzword99@aws/x", "postgres.abc:p%zzword99 x"):
        monkeypatch.setenv("DATABASE_URL", bad)
        for cmd in ("status", "bootstrap"):
            assert cli.main([cmd]) == 1
    cap = capsys.readouterr()
    assert "zzword99" not in cap.out + cap.err and "URL-encoded" in cap.err


def test_blocked_series_does_not_stop_generation_and_stays_visible(factory):
    _, repo = factory
    cli.main(["migrate"])
    s = repo.one("insert into stories(kind,category,title,theme,planned_parts) values('series','c','S','t',4) returning id")["id"]
    eps = [repo.one("insert into episodes(story_id,number,status) values(%s,%s,'rendered') returning id", s, n)["id"] for n in (1, 2, 3)]
    for e, state in zip(eps, ("failed", "ready", "ready"), strict=True):
        repo.q("insert into content_queue(episode_id,status) values(%s,%s)", e, state)
    assert repo.backlog() == 0 and [r["id"] for r in repo.needs_decision()] == [eps[0]]
    repo.allow_out_of_order(eps[1])
    assert repo.backlog() == 2
    repo.abandon(s)
    assert repo.backlog() == 0 and repo.needs_decision() == [] and {r["status"] for r in repo.q("select status from content_queue")} == {"rejected"}


def test_publishing_commands_work_without_the_rendering_packages(dsn):
    code = ("import sys\nfor m in ('numpy','cv2','onnxruntime','soundfile','kokoro_onnx','anthropic'): sys.modules[m]=None\n"
            "from src import cli\nfrom src.analytics import metrics\napp=cli.App(); app.publisher(); app.storage(); assert cli.main(['status'])==0\n")
    p = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                       env=os.environ | SECRETS | {"DATABASE_URL": dsn, "META_PAGE_ID": "1", "SUPABASE_URL": "https://x.supabase.co"})
    assert p.returncode == 0 and "mode:" in p.stdout, p.stderr
