"""Picture and motion providers behind two small interfaces. Add a provider by adding a class and a line in the factory functions.

ImageProvider.generate(prompt, refs: list[jpeg bytes], out) -> Path
MotionProvider.animate(image, prompt, seconds, out) -> Path   (AI video; the free depth camera lives in depth_motion.py)
"""
import base64
import logging
import math
import re
import time
from pathlib import Path

import cv2
import numpy as np

from ..errors import AuthError, PermanentError, QuotaError, TransientError

log = logging.getLogger("provider")


def small_jpeg(path: Path, side=500, q=90) -> bytes:
    im = cv2.imread(str(path))
    s = side / max(im.shape[:2])
    return cv2.imencode(".jpg", cv2.resize(im, None, fx=s, fy=s, interpolation=cv2.INTER_AREA), [1, q])[1].tobytes()


def save_checked(data: bytes, out: Path) -> Path:
    """Refuses broken, landscape or blank pictures before they reach a video."""
    im = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if im is None:
        raise TransientError("the picture file is broken")
    if im.shape[0] < im.shape[1]:
        raise TransientError("the picture is not vertical")
    if im.std() < 9:
        raise TransientError("the picture is blank")
    cv2.imwrite(str(out), im, [1, 95])
    return out


def _busy(r):
    if r.status_code == 429 and re.search(r"\b3040\b|capacity temporarily", r.text, re.I):      # a crowded data centre, not our daily allowance
        raise TransientError("cloudflare is out of capacity for a moment")


class CloudflareImages:
    """FLUX.2 [klein] 4B on Workers AI. 10,000 neurons a day are free; the guard below stops before they run out."""
    name, max_refs = "cloudflare", 4
    MODEL = "@cf/black-forest-labs/flux-2-klein-4b"

    def __init__(self, http, account, token, cfg, repo):
        self.http, self.cfg, self.repo, self.token = http, cfg, repo, token
        self.url = f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/{self.MODEL}"

    def generate(self, prompt, refs, out):
        w, h, refs = self.cfg["images.width"], self.cfg["images.height"], refs[: self.max_refs]
        neurons = 104.2 * math.ceil(w * h / 2**20) + 21.48 * len(refs)
        if self.repo and self.repo.used_today(self.name)["units"] + neurons > self.cfg["images.daily_neurons"]:
            raise QuotaError("today's free Cloudflare picture allowance is used up; it resets at 00:00 UTC")
        form = {"prompt": (None, prompt), "width": (None, str(w)), "height": (None, str(h))}
        form |= {f"input_image_{i}": (f"ref{i}.jpg", r, "image/jpeg") for i, r in enumerate(refs)}
        r = self.http.request(self.name, "image", "POST", self.url, headers={"Authorization": f"Bearer {self.token}"}, files=form, units=neurons, classify=_busy)
        d = r.json()
        b64 = (d.get("result") or d).get("image")
        if not b64:
            raise TransientError("cloudflare returned no picture")
        return save_checked(base64.b64decode(b64), out)


class Fal:
    """fal.ai queue API: pictures and image-to-video from many vendors with one key (paid)."""
    name, max_refs = "fal", 4

    def __init__(self, http, key, cfg, repo, sleep=time.sleep):
        self.http, self.cfg, self.repo, self.sleep, self.h = http, cfg, repo, sleep, {"Authorization": f"Key {key}"}

    def _run(self, model, body, cost, timeout=900):
        q = self.http.request("fal", f"submit {model}", "POST", f"https://queue.fal.run/{model}", headers=self.h, json=body, cost=cost).json()
        end = time.time() + timeout
        while time.time() < end:
            s = self.http.request("fal", "status", "GET", q["status_url"], headers=self.h).json()
            if s["status"] == "COMPLETED":
                if s.get("error"):
                    raise PermanentError(f"fal: {str(s['error'])[:200]}")
                return self.http.request("fal", "result", "GET", q["response_url"], headers=self.h).json()
            self.sleep(4)
        raise TransientError("fal job timed out")

    @staticmethod
    def _uri(data: bytes):
        return "data:image/jpeg;base64," + base64.b64encode(data).decode()

    def generate(self, prompt, refs, out):
        c = self.cfg
        body = {"prompt": prompt, "aspect_ratio": "9:16", "num_images": 1}
        if refs:
            body["image_urls"] = [self._uri(r) for r in refs[: self.max_refs]]
        d = self._run(c["images.fal_model"] if refs else c["images.fal_text_model"], body, c["images.fal_cost"])
        return save_checked(self.http.request("fal", "download", "GET", d["images"][0]["url"]).content, out)

    def animate(self, image, prompt, seconds, out):
        c, secs = self.cfg, max(3, min(10, math.ceil(seconds)))
        cost = secs * c["motion.fal_cost_per_second"]
        if self.repo and self.repo.used_today("fal")["cost"] + cost > c["motion.daily_budget_usd"]:
            raise QuotaError("the daily AI video budget is reached")
        body = {"prompt": prompt, c["motion.fal_image_field"]: self._uri(small_jpeg(image, 1280, 94)), "duration": secs,
                "resolution": c["motion.fal_resolution"], **c["motion.fal_params"]}
        d = self._run(c["motion.fal_model"], body, cost)
        out.write_bytes(self.http.request("fal", "download", "GET", d["video"]["url"]).content)
        return out


    def talk(self, image, wav: Path, seconds, prompt, out):
        """Picture + our own voice track -> acted, lip-synced clip."""
        c = self.cfg
        cost = math.ceil(seconds) * c["motion.fal_avatar_cost_per_second"]
        if self.repo and self.repo.used_today("fal")["cost"] + cost > c["motion.daily_budget_usd"]:
            raise QuotaError("the daily AI video budget is reached")
        d = self._run(c["motion.fal_avatar_model"], {"image_url": self._uri(small_jpeg(image, 1280, 94)), "prompt": prompt,
                                                     "audio_url": "data:audio/wav;base64," + base64.b64encode(wav.read_bytes()).decode()}, cost)
        out.write_bytes(self.http.request("fal", "download", "GET", d["video"]["url"]).content)
        return out


class MockImages:
    """Painted placeholder landscapes for tests and the offline demo. Never used unless configured."""
    name, max_refs = "mock", 4

    def generate(self, prompt, refs, out):
        rng = np.random.default_rng(abs(hash(prompt)) % 2**32)
        h, w = 1280, 720
        y = np.linspace(0, 1, h)[:, None]
        a, b = np.array([70, 60, 95 + rng.integers(0, 60)]), np.array([120, 190, 250])
        im = np.repeat((a * (1 - y) + b * y)[:, None, :], w, 1).astype(np.uint8)
        cv2.circle(im, (int(rng.integers(180, 540)), int(rng.integers(330, 520))), 64, (190, 235, 255), -1, cv2.LINE_AA)
        for k in range(5):
            base, col = 560 + k * 130, (np.array([105, 105, 150]) * (1 - k * 0.17)).astype(int).tolist()
            xs = np.arange(0, w + 20, 20)
            ys = base + 55 * np.sin(xs / (70 + 25 * k) + rng.uniform(0, 6)) + 25 * np.sin(xs / 31 + rng.uniform(0, 6))
            cv2.fillPoly(im, [np.vstack([np.c_[xs, ys], [w + 20, h], [0, h]]).astype(np.int32)], col, cv2.LINE_AA)
        for x, s in ((250, 1.0), (460, 0.72)):
            foot, c = 1010, (38, 44, 70)
            cv2.fillPoly(im, [np.array([[x - 62 * s, foot], [x - 34 * s, foot - 250 * s], [x + 34 * s, foot - 250 * s], [x + 62 * s, foot]], np.int32)], c, cv2.LINE_AA)
            cv2.circle(im, (int(x), int(foot - 285 * s)), int(38 * s), (70, 95, 140), -1, cv2.LINE_AA)
        im = cv2.add(cv2.GaussianBlur(im, (0, 0), 1.2), rng.integers(0, 9, im.shape, np.uint8))
        cv2.imwrite(str(out), im, [1, 95])
        return out


def make_images(name, cfg, http, repo):
    if name == "cloudflare":
        return CloudflareImages(http, cfg.env("CLOUDFLARE_ACCOUNT_ID", True), cfg.env("CLOUDFLARE_API_TOKEN", True), cfg, repo)
    if name == "fal":
        return Fal(http, cfg.env("FAL_KEY", True), cfg, repo)
    if name == "mock":
        return MockImages()
    raise AuthError(f"unknown image provider '{name}'")


def make_motion(cfg, http, repo):
    if cfg["motion.mode"] == "depth" or cfg["motion.daily_budget_usd"] <= 0:
        return None
    return Fal(http, cfg.env("FAL_KEY", True), cfg, repo)
