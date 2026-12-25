"""Free 3D camera: estimates depth for a still picture, then moves a virtual camera through it frame by frame."""
import logging
import math
import subprocess
from pathlib import Path

import cv2
import numpy as np

from ..errors import PermanentError
from .puppet import Puppet

log = logging.getLogger("motion")
W, H, S = 1080, 1920, 4                                # S: camera maths runs on a 270x480 grid
_session: dict = {}
# dx, dy = sideways travel in pixels between the nearest and farthest point; zoom = dolly
MOVES = {"push_in": (12, 6, .15), "pull_out": (-10, -4, -.15), "orbit_left": (-66, 0, .06), "orbit_right": (66, 0, .06),
         "crane_up": (0, 66, .05), "crane_down": (0, -66, .05), "drift": (48, -20, .07)}
GRADE = {"tender": (1.03, 1.0, .95), "hopeful": (1.05, 1.015, .93), "tense": (.96, .985, 1.03), "sorrowful": (.95, .98, 1.02)}
LIGHT = {"tender": (.20, (255, 214, 150)), "hopeful": (.30, (255, 220, 150)), "tense": (.13, (150, 170, 200)), "sorrowful": (.13, (160, 180, 210))}


def cover(img: np.ndarray, w=W, h=H) -> np.ndarray:
    k = max(w / img.shape[1], h / img.shape[0])
    r = cv2.resize(img, (max(w, round(img.shape[1] * k)), max(h, round(img.shape[0] * k))),
                   interpolation=cv2.INTER_LANCZOS4 if k > 1 else cv2.INTER_AREA)
    y, x = (r.shape[0] - h) // 2, (r.shape[1] - w) // 2
    return r[y:y + h, x:x + w]


def estimate_depth(cfg, rgb: np.ndarray) -> np.ndarray:
    """1 = near, 0 = far, on the small camera grid."""
    model = cfg.model_dir / "depth_anything_v2_vits.onnx"
    if model.exists():
        if str(model) not in _session:
            import onnxruntime as ort
            _session[str(model)] = ort.InferenceSession(str(model), providers=["CPUExecutionProvider"])
        ses = _session[str(model)]
        x = cv2.resize(rgb, (518, 518), interpolation=cv2.INTER_CUBIC).astype(np.float32) / 255
        x = ((x - (.485, .456, .406)) / (.229, .224, .225)).transpose(2, 0, 1)[None].astype(np.float32)
        d = ses.run(None, {ses.get_inputs()[0].name: x})[0].squeeze().astype(np.float32)
    else:
        log.warning("depth model missing: using a simple perspective guess")
        yy, xx = np.mgrid[0:518, 0:518].astype(np.float32) / 517
        d = .75 * yy + .55 * np.exp(-(((xx - .5) / .25) ** 2 + ((yy - .55) / .3) ** 2))
    d = cv2.resize(d, (W // S, H // S), interpolation=cv2.INTER_AREA)
    lo, hi = np.percentile(d, (2, 98))
    d = np.clip((d - float(lo)) / max(float(hi - lo), 1e-6), 0, 1)
    d = cv2.dilate(d, np.ones((5, 5), np.uint8))       # outlines travel with the subject instead of tearing off it
    return cv2.GaussianBlur(d, (0, 0), 2.6)


def _beams(mood, rng) -> np.ndarray:
    """Soft slanted light (or mist) texture, twice as wide as the frame so that it can drift."""
    h, w = H // 8, W // 4
    n = cv2.GaussianBlur(rng.random((1, w * 2 + h * 2), np.float32), (0, 0), 9)[0]
    n = np.clip((n - n.mean()) / (n.std() * 2.2), 0, 1)
    yy, xx = np.mgrid[0:h, 0:w * 2]
    slant = .55 if mood in ("tender", "hopeful") else .1
    t = n[(xx + yy * slant).astype(int) % len(n)] * np.linspace(1, .08, h)[:, None]
    if slant < .2:
        t = cv2.GaussianBlur(cv2.resize(rng.random((9, 14), np.float32), (w * 2, h), interpolation=cv2.INTER_CUBIC), (0, 0), 6)
        t = np.clip((t - .45) * 2, 0, 1) * np.linspace(.35, 1, h)[:, None]
    amt, color = LIGHT[mood]
    return (np.clip(t, 0, 1)[..., None] * np.array(color, np.float32) * amt).astype(np.uint8)


def _sprite(r: int) -> np.ndarray:
    y, x = np.mgrid[-r:r + 1, -r:r + 1].astype(np.float32) / r
    return np.clip(1 - np.sqrt(x * x + y * y), 0, 1) ** 2


def render_clip(cfg, image: Path, out: Path, duration: float, camera: str, mood: str, seed: int, puppets=(), tighter=0.0) -> Path:
    """puppets: [(rig, jaw per frame, lips per frame, loudness per frame)] from puppet.py"""
    bgr = cv2.imread(str(image))
    if bgr is None:
        raise PermanentError(f"unreadable scene picture {Path(image).name}")
    rng, fps, mood = np.random.default_rng(seed), cfg["render.fps"], mood if mood in LIGHT else "tender"
    img = cover(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
    depth = estimate_depth(cfg, img)
    img = cv2.addWeighted(img, 1.35, cv2.GaussianBlur(img, (0, 0), 1.6), -.35, 0)
    img = cv2.merge([cv2.LUT(c, np.clip(np.arange(256) * g, 0, 255).astype(np.uint8)) for c, g in zip(cv2.split(img), GRADE[mood])])

    yy, xx = np.mgrid[0:H // S, 0:W // S].astype(np.float32)
    ys, xs = (yy + .5) * S - .5, (xx + .5) * S - .5
    cx, cy = W / 2, H * .45
    r2 = ((xs / W - .5) / .75) ** 2 + ((ys / H - .47) / .72) ** 2
    vig = cv2.resize((np.clip(1 - .55 * np.clip(r2 - .25, 0, 1), 0, 1) * 255).astype(np.uint8), (W, H), interpolation=cv2.INTER_LINEAR)
    vig = cv2.merge([vig] * 3)
    beams, tint = _beams(mood, rng), np.array(LIGHT[mood][1], np.float32) / 255
    motes = [(rng.random(), rng.random(), z, _sprite(int(2 + 9 * z ** 2)), rng.uniform(.25, .8), rng.uniform(0, 6.3))
             for z in rng.uniform(.25, 1, 46)]
    dx, dy, zoom = MOVES.get(camera, MOVES["drift"])
    k = min(1.0, .55 + duration / 11)                  # short shots travel less, so speed on screen stays even
    base, focus, n = 1.075 + max(0, -zoom) * k * .55, float(np.median(depth[H // S // 4:H // S * 3 // 4, W // S // 4:W // S * 3 // 4])), max(1, round(duration * fps))
    ph = rng.uniform(0, 6.3, 4)
    base *= 1 + tighter                                # cutting back to a framing: a little closer each time, centred on the face
    if tighter and puppets:
        cx, cy = puppets[0][0]["face"][0] * W, puppets[0][0]["face"][1] * H + H * .04
    edges = float(np.percentile(cv2.magnitude(cv2.Sobel(depth, cv2.CV_32F, 1, 0), cv2.Sobel(depth, cv2.CV_32F, 0, 1)), 97))
    calm = float(np.clip(.42 / max(edges, .05), .5, 1))   # hard cut-out subjects get a smaller sideways move, so edges stay clean
    dx, dy = dx * calm, dy * calm
    faces = [(Puppet(img, rig, seed + j), *tracks) for j, (rig, *tracks) in enumerate(puppets)]

    enc = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(fps), "-i", "-",
                            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "14", "-pix_fmt", "yuv420p", str(out)], stdin=subprocess.PIPE)
    try:
        for i in range(n):
            u, t = i / max(n - 1, 1) - .5, i / fps     # u runs -0.5 .. 0.5
            sx = dx * k * u + 3.5 * math.sin(t * .9 + ph[0]) + 1.5 * math.sin(t * 2.1 + ph[1])
            sy = dy * k * u + 3.0 * math.sin(t * .8 + ph[2]) + 1.5 * math.sin(t * 1.9 + ph[3])
            z = zoom * k * (u + .5)
            d = depth
            for _ in range(2):                         # look depth up where the ray lands, not where it starts
                zz = base * (1 + z * (.35 + .9 * d))
                mx = cx + (xs - cx) / zz + sx * (d - focus)
                my = cy + (ys - cy) / zz + sy * (d - focus)
                d = cv2.remap(depth, (mx + .5) / S - .5, (my + .5) / S - .5, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
            src = img
            if faces:                                  # paint this frame's mouths and eyes, then turn the heads with the camera map
                src, bx, by = img.copy(), mx, my
                for face, jaw, lips, loud in faces:
                    q = min(i, len(jaw) - 1)
                    face.draw(src, t, jaw[q], lips[q])
                    ax, ay = face.sway(bx, by, t, loud[q])
                    mx, my = mx + ax.astype(np.float32), my + ay.astype(np.float32)
            m1, m2 = (cv2.resize(m, (W, H), interpolation=cv2.INTER_LINEAR) for m in (mx, my))
            f = cv2.remap(src, m1, m2, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT_101)
            f = cv2.multiply(f, vig, scale=1 / 255)
            o = int(t * 5) % (W // 4)
            frac = (t * 5) % 1
            b = cv2.addWeighted(beams[:, o:o + W // 4], 1 - frac, beams[:, o + 1:o + 1 + W // 4], frac, 0)
            f = cv2.add(f, cv2.resize(b, (W, H), interpolation=cv2.INTER_LINEAR))
            for px, py, zz_, sp, amt, p in motes:
                x = int((px * W + sx * zz_ * 1.6 + 14 * math.sin(t * .5 + p) + t * 9 * zz_) % W)
                y = int((py * H - t * 16 * zz_ + sy * zz_ * 1.6) % H)
                r = sp.shape[0] // 2
                if r <= x < W - r and r <= y < H - r:
                    a = amt * (.55 + .45 * math.sin(t * 1.3 + p)) * 190
                    roi = f[y - r:y + r + 1, x - r:x + r + 1]
                    cv2.add(roi, (sp[..., None] * tint * a).astype(np.uint8), dst=roi)
            enc.stdin.write(f.tobytes())
    finally:
        enc.stdin.close()
        code = enc.wait()
    if code:
        raise PermanentError("ffmpeg could not encode a scene")
    return out
