import base64
import json
from pathlib import Path

import cv2
import httpx
import numpy as np
import pytest

from src.config import Config
from src.errors import AuthError, ContentRejected, PermanentError, QuotaError, TransientError
from src.http import Http
from src.storage import SupabaseStorage
from src.video import scene_generator
from src.video.video_provider import CloudflareImages, Fal, MockImages

SAMPLE = json.loads((Path(__file__).parent / "fixtures/sample_episode.json").read_text())


def picture(w=720, h=1280, flat=False):
    im = np.full((h, w, 3), 90, np.uint8) if flat else np.random.default_rng(1).integers(0, 255, (h, w, 3), np.uint8)
    return cv2.imencode(".jpg", im)[1].tobytes()


def http(handler):
    return Http(transport=httpx.MockTransport(handler), sleep=lambda s: None)


class Used:
    def __init__(self, units=0, cost=0):
        self.u = {"units": units, "cost": cost}

    def used_today(self, service): return self.u


def test_cloudflare_request_and_daily_guard(tmp_path):
    seen = {}

    def h(r):
        seen["url"], seen["body"], seen["auth"] = str(r.url), r.content, r.headers["authorization"]
        return httpx.Response(200, json={"success": True, "result": {"image": base64.b64encode(picture()).decode()}})
    out = CloudflareImages(http(h), "acc", "tok", Config(), Used()).generate("a well", [b"REFBYTES"], tmp_path / "a.jpg")
    assert cv2.imread(str(out)).shape[:2] == (1280, 720) and seen["auth"] == "Bearer tok" and "acc/ai/run/@cf/black-forest-labs/flux-2-klein-4b" in seen["url"]
    assert all(x in seen["body"] for x in (b'name="prompt"', b'name="width"', b'name="input_image_0"; filename=', b"REFBYTES"))
    with pytest.raises(QuotaError):
        CloudflareImages(http(h), "acc", "tok", Config(), Used(units=9700)).generate("a", [], tmp_path / "b.jpg")


@pytest.mark.parametrize("data,why", [(b"junk", "broken"), (picture(1280, 720), "vertical"), (picture(flat=True), "blank")])
def test_bad_pictures_are_refused(tmp_path, data, why):
    h = lambda r: httpx.Response(200, json={"result": {"image": base64.b64encode(data).decode()}})  # noqa: E731
    with pytest.raises(TransientError, match=why):
        CloudflareImages(http(h), "a", "t", Config(), None).generate("x", [], tmp_path / "a.jpg")


def test_fal_video_queue_and_budget(tmp_path):
    cfg, polls = Config({"motion.daily_budget_usd": 5}), []
    img = tmp_path / "i.jpg"
    img.write_bytes(picture())

    def h(r):
        u = str(r.url)
        if r.method == "POST":
            b = json.loads(r.content)
            assert b["start_image_url"].startswith("data:image/jpeg") and b["duration"] == 6 and b["audio"] is False and r.headers["authorization"] == "Key k"
            return httpx.Response(200, json={"status_url": "https://queue.fal.run/s", "response_url": "https://queue.fal.run/r"})
        if u.endswith("/s"):
            polls.append(1)
            return httpx.Response(200, json={"status": "COMPLETED" if len(polls) > 2 else "IN_PROGRESS"})
        return httpx.Response(200, json={"video": {"url": "https://cdn.test/v.mp4"}}) if u.endswith("/r") else httpx.Response(200, content=b"VIDEO")
    out = Fal(http(h), "k", cfg, Used(), sleep=lambda s: None).animate(img, "p", 5.4, tmp_path / "v.mp4")
    assert out.read_bytes() == b"VIDEO"
    with pytest.raises(QuotaError):
        Fal(http(h), "k", cfg, Used(cost=4.9)).animate(img, "p", 5, tmp_path / "v.mp4")


def test_http_errors_are_typed_and_retried():
    n = []

    def flaky(r):
        n.append(1)
        return httpx.Response(503) if len(n) < 3 else httpx.Response(200)
    assert http(flaky).request("x", "y", "GET", "https://t").status_code == 200 and len(n) == 3
    for code, err in ((401, AuthError), (429, QuotaError), (400, PermanentError), (500, TransientError)):
        with pytest.raises(err):
            http(lambda r, c=code: httpx.Response(c)).request("x", "y", "GET", "https://t", retries=0)


def test_supabase_storage(tmp_path):
    files = {}

    def h(r):
        p = r.url.path
        if p.endswith("/bucket"):
            assert json.loads(r.content)["public"] is False
            return httpx.Response(400, json={"error": "Duplicate", "message": "The resource already exists"})
        if r.method == "POST":
            files[p.replace("/object/", "/object/authenticated/")] = r.content
            return httpx.Response(200, json={})
        if r.method == "DELETE":
            files.clear()
            return httpx.Response(200, json=[])
        return httpx.Response(200, content=files[p])
    s = SupabaseStorage(http(h), "https://x.supabase.co/", "key")
    s.ensure()
    (tmp_path / "a.mp4").write_bytes(b"123")
    s.upload(tmp_path / "a.mp4", "e/a.mp4")
    assert s.download("e/a.mp4", tmp_path / "o/b.mp4").read_bytes() == b"123"
    s.delete(["e/a.mp4"])
    assert not files


# ---- scenes: fallbacks -----------------------------------------------------------
class Flaky(MockImages):
    def __init__(self, bad):
        self.bad, self.prompts = bad, []

    def generate(self, prompt, refs, out):
        self.prompts.append(prompt)
        if any(b in prompt for b in self.bad):
            raise TransientError("no")
        return super().generate(prompt, refs, out)


class Mem:
    def __init__(self): self.rows = {}
    def scenes(self, eid): return self.rows
    def save_scene(self, eid, i, **f): self.rows.setdefault(i, {"image_path": None, "image_provider": None}).update(f)


class Store:
    def upload(self, src, path): return path


def make(monkeypatch, tmp_path, bad):
    from src.database.models import SceneTiming, Timeline
    monkeypatch.setattr(scene_generator.depth_motion, "render_clip", lambda cfg, im, out, *a, **k: out)
    cfg, scenes = Config(), [{**s, "visual": f"UNIQ{i} " + s["visual"], "same_picture_as": 0} for i, s in enumerate(SAMPLE["scenes"][:4])]
    cast = {c["key"]: c for c in SAMPLE["new_characters"]} | {"jesus": {"key": "jesus", **cfg.style["jesus"]}}
    prov, repo = Flaky(bad), Mem()
    tl = Timeline([SceneTiming(i * 5, 5) for i in range(4)], [], tmp_path / "v.wav", 20)
    g = scene_generator.SceneGenerator(cfg, repo, Store(), prov)
    return g.make("abcdef12", scenes, cast, {}, {}, tl, tmp_path), prov, repo


def test_plainer_prompt_rescues_a_scene(monkeypatch, tmp_path):
    (clips, _, reused), prov, repo = make(monkeypatch, tmp_path, ["UNIQ1"])
    assert len(clips) == 4 and reused == 0 and len(prov.prompts) == 6


def test_one_scene_may_reuse_a_picture_but_not_two(monkeypatch, tmp_path):
    places = ["quiet emotional moment"]
    (_, _, reused), _, repo = make(monkeypatch, tmp_path, ["UNIQ1", *places])
    assert reused == 1 and repo.rows[1]["image_provider"] == "reused"
    with pytest.raises(ContentRejected):
        make(monkeypatch, tmp_path, ["UNIQ1", "UNIQ2", *places])


def test_a_busy_data_centre_is_not_mistaken_for_the_daily_limit(tmp_path):
    def reply(code, msg):
        return http(lambda r: httpx.Response(429, json={"errors": [{"code": code, "message": msg}]}))
    for code, msg, err in ((3040, "Capacity temporarily exceeded, please try again.", TransientError), (3036, "you have used up your daily free allocation of 10,000 neurons", QuotaError)):
        with pytest.raises(err):
            CloudflareImages(reply(code, msg), "a", "t", Config(), None).generate("x", [], tmp_path / "a.jpg")
