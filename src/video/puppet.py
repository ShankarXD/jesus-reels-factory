"""Makes painted characters talk, blink and move their heads. No AI video involved.

A rig is measured once per picture (face_rig.py). All values are fractions of the picture width/height:
{"key", "mouth": [x, y, width, degrees], "chin": y, "eyes": [[x, y, rx, ry], ...], "face": [x, y, rx, ry]}"""
import math
import re
import wave

import cv2
import numpy as np

# how far the jaw opens, and how narrow (+) or wide (-) the lips get, per sound
SHAPES = [(r"[mbp]", 0.0, 0), (r"[fv]", .16, 0), (r"oo|ou|ow|[ouw]", .62, .26), (r"a[iy]?|ea", 1.0, 0), (r"[eiy]+", .55, -.10),
          (r"th|[lnrdt]", .32, 0), (r"[szcxjgkq]h?|h", .26, -.04)]
VIS = re.compile("|".join(f"(?P<g{i}>{p})" for i, (p, _, _) in enumerate(SHAPES)))


def smooth(x):
    x = np.clip(x, 0, 1)
    return x * x * (3 - 2 * x)


def mouth_track(timeline, start: float, seconds: float, speaker: str, fps: int):
    """Per frame: jaw opening 0-1, lip narrowing, loudness. Shapes come from the words, strength from the real sound."""
    n = max(1, round(seconds * fps))
    with wave.open(str(timeline.voice_wav)) as f:
        sr = f.getframerate()
        f.setpos(min(f.getnframes(), int(start * sr)))
        a = np.frombuffer(f.readframes(int(seconds * sr)), "<i2").astype(np.float32) / 32768
    hop = sr // fps
    a = np.pad(a, (0, max(0, n * hop - len(a))))[: n * hop].reshape(n, hop)
    env = np.sqrt((a ** 2).mean(1))
    env = np.clip(env / .16, 0, 1) ** .55
    jaw, lips, t = np.zeros(n), np.zeros(n), start + (np.arange(n) + .5) / fps
    talking = np.zeros(n)
    for w in timeline.words:
        if w.speaker != speaker or w.end < start or w.start > start + seconds:
            continue
        shapes = [SHAPES[int(m.lastgroup[1:])][1:] for m in VIS.finditer(w.text.lower())] or [(.4, 0)]
        i = (t >= w.start) & (t < w.end)
        pos = (t[i] - w.start) / max(w.end - w.start, 1e-3) * len(shapes) - .5
        ks = np.arange(len(shapes))
        jaw[i], lips[i], talking[i] = np.interp(pos, ks, [s[0] for s in shapes]), np.interp(pos, ks, [s[1] for s in shapes]), 1
    jaw *= talking * (.15 + .85 * env) * (env > .06)
    k = np.array([.22, .56, .22])
    return np.convolve(jaw, k, "same"), np.convolve(lips * talking, k, "same"), np.convolve(env * talking, np.ones(5) / 5, "same")


class Puppet:
    def __init__(self, img: np.ndarray, rig: dict, seed: int):
        h, w = img.shape[:2]
        self.img, self.rng = img, np.random.default_rng(seed)
        x, y, mw, deg = rig["mouth"]
        self.mx, self.my, self.hw, self.ang = x * w, y * h, mw * w / 2, math.radians(deg)
        self.fx, self.fy, self.rx, self.ry = rig["face"][0] * w, rig["face"][1] * h, rig["face"][2] * w, rig["face"][3] * h
        self.chin = max(rig["chin"] * h - self.my, self.hw * .7)
        self.eyes = [(e[0] * w, e[1] * h, max(3, e[2] * w * 1.12), max(3, e[3] * h * 1.15)) for e in rig["eyes"]]
        self.eyes = self._find_eyes(self.eyes)
        self.phase = self.rng.uniform(0, 6.3, 4)
        self.blinks, t = [], self.rng.uniform(.6, 1.8)
        while t < 60:
            self.blinks.append(t)
            t += self.rng.uniform(1.8, 4.2)
        self._mouth_grid(rig)

    def _find_eyes(self, eyes):
        """Accepts eyes only if both show the bright-dark-bright pattern of a real eye close to the reported place, and match each other.
        Otherwise there is no blinking: a missing blink goes unnoticed, a wrong one ruins the shot."""
        out = []
        for ex, ey, rx, ry in eyes:
            if rx < 10 or ry < 7:
                return []
            H, W = self.img.shape[:2]
            m = int(rx * 2.4)
            x0, x1, y0, y1 = int(max(0, ex - m)), int(min(W, ex + m)), int(max(0, ey - m)), int(min(H, ey + m))
            if x1 - x0 < m or y1 - y0 < m:
                return []
            g = cv2.cvtColor(self.img[y0:y1, x0:x1], cv2.COLOR_RGB2GRAY).astype(np.float32)
            a, b = max(3, int(rx * .5) | 1), max(3, int(ry * .75) | 1)
            mean = cv2.blur(g, (a, b), borderType=cv2.BORDER_REPLICATE)
            d = int(rx * .72)
            side = np.minimum(np.roll(mean, d, 1), np.roll(mean, -d, 1))
            ring = side - mean                                              # white of the eye left and right of a dark iris
            ring[:, :d + 1] = ring[:, -d - 1:] = -99
            yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float32)
            r2 = ((xx - ex) / (rx * .8)) ** 2 + ((yy - ey) / (ry * .9)) ** 2
            near = np.where(r2 < 1, ring - 6 * r2, -99)
            i, j = np.unravel_index(int(near.argmax()), near.shape)
            if ring[i, j] < 26 or r2[i, j] > .55:
                return []
            out.append((.4 * ex + .6 * (x0 + j), .4 * ey + .6 * (y0 + i), rx, ry))
        if len(out) != 2:
            return []
        (ax, ay, ar, _), (bx, by, br, _) = out
        gap = abs(bx - ax)
        return out if gap > 1.7 * max(ar, br) and gap < 7 * min(ar, br) and abs(ay - by) < gap * .35 and .55 < ar / br < 1.8 else []

    # ---- mouth ---------------------------------------------------------------
    def _mouth_grid(self, rig):
        H, W = self.img.shape[:2]
        rx, up, dn = self.hw * 2.6, self.hw * .8, self.chin * 1.75
        m = abs(math.sin(self.ang)) * rx
        self.box = [int(max(0, self.mx - rx)), int(max(0, self.my - up - m)), int(min(W, self.mx + rx)), int(min(H, self.my + dn + m))]
        x0, y0, x1, y1 = self.box
        yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float32)
        dx, dy, c, s = xx - self.mx, yy - self.my, math.cos(self.ang), math.sin(self.ang)
        self.xx, self.yy, self.u, self.v = xx, yy, dx * c + dy * s, -dx * s + dy * c
        q = np.clip(1 - (self.u / self.hw) ** 2, 0, 1)
        self.lens = q ** .75                                              # opening profile along the lips
        self.jaw = np.exp(-(self.u / (self.hw * 1.75)) ** 2)              # how much of the jaw follows
        self.deep = smooth(self.v / (self.chin * .55))
        self.fade = 1 - smooth((self.v - self.chin * .95) / (self.chin * .7))
        self.near = np.exp(-(self.u / (self.hw * 1.5)) ** 2 - (self.v / (self.hw * .9)) ** 2)
        hem = smooth((rx - np.abs(dx)) / (self.hw * .9)) * smooth((dy + up + m) / (self.hw * .5))      # nothing moves at the box border, so no seam shows
        self.jaw, self.near = self.jaw * hem, self.near * hem
        ex, ey = np.mean([e[0] for e in rig["eyes"]]) * W, np.mean([e[1] for e in rig["eyes"]]) * H
        cx, cy, r = (ex + self.mx) / 2, (ey + self.my) / 2, max(4, self.hw * .5)      # skin around the nose shows the light on the face, a dark beard does not
        skin = self.img[int(max(0, cy - r)):int(cy + r), int(max(0, cx - r)):int(cx + r)].reshape(-1, 3)
        light = skin.mean(0) / max(float(skin.mean()), 1) * np.clip(float(skin.max(1).mean()) / 190, .5, 1.1) if len(skin) else np.ones(3)
        self.light = (.65 + .35 * light / max(float(light.mean()), .1)) * np.clip(float(light.mean()), .5, 1.05)

    def _talk(self, out, jaw, lips):
        g = jaw * min(self.hw * .95, self.chin * .42)                     # opening in pixels
        if g < .6 and abs(lips) < .02:
            return
        x0, y0, x1, y1 = self.box
        lens = g * self.lens
        u = self.u * (1 + lips * self.near)
        low = (lens * (1 - self.deep) + g * self.jaw * self.deep) * self.fade
        v = np.where(self.v > 0, self.v - low, self.v + g * .10 * self.near)
        v = np.where((self.v > 0) & (v < 0), 0, v)
        c, s = math.cos(self.ang), math.sin(self.ang)
        sx, sy = (self.mx + u * c - v * s).astype(np.float32), (self.my + u * s + v * c).astype(np.float32)
        roi = cv2.remap(out, sx, sy, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT_101).astype(np.float32)
        if g >= 1.5:
            top, bottom = self.v + g * .06, lens - self.v
            a = np.clip(top / 1.6, 0, 1) * np.clip(bottom / 1.6, 0, 1) * (self.lens > 0)
            depth = np.clip(self.v / np.maximum(lens, 1), 0, 1)
            inside = np.array([58, 20, 24], np.float32) * (1 - .45 * np.exp(-((depth - .45) / .3) ** 2))[..., None]
            tongue = np.clip(1 - ((self.u / (self.hw * .62)) ** 2 + ((self.v - lens * 1.02) / max(g * .42, 1)) ** 2), 0, 1) ** .5
            inside += (np.array([176, 74, 72], np.float32) - inside) * (tongue * min(1, g / (self.hw * .35)))[..., None]
            th = min(g * .36, self.hw * .24)
            teeth = np.clip((th * np.sqrt(np.clip(1 - (self.u / (self.hw * .86)) ** 2, 0, 1)) - self.v) / 1.5, 0, 1) * np.clip((self.hw * .86 - np.abs(self.u)) / 1.5, 0, 1)
            inside += (np.array([238, 230, 214], np.float32) * (.80 + .2 * self.lens)[..., None] - inside) * teeth[..., None]
            line = np.exp(-(top / 2.6) ** 2) + np.exp(-(bottom / 3.2) ** 2)
            roi *= (1 - .55 * np.clip(line, 0, 1) * (self.lens > .02) * min(1, g / 8))[..., None]
            roi += (inside * self.light - roi) * a[..., None]
        out[y0:y1, x0:x1] = np.clip(roi, 0, 255).astype(np.uint8)

    # ---- eyes -------------------------------------------------------------------
    def _blink(self, out, t):
        c = max((math.exp(-((t - b) / .062) ** 2) for b in self.blinks), default=0)
        if c < .06:
            return
        c = min(1, c * 1.15)
        H, W = out.shape[:2]
        for ex, ey, rx, ry in self.eyes:
            x0, x1, y0, y1 = int(max(0, ex - rx)), int(min(W, ex + rx + 1)), int(max(0, ey - ry * 1.1)), int(min(H, ey + ry * 1.15))
            if x1 - x0 < 4 or y1 - y0 < 4:
                continue
            yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float32)
            arc = np.sqrt(np.clip(1 - ((xx - ex) / rx) ** 2, 0, 1))
            top, bot = ey - ry * arc, ey + ry * arc * .92
            lid = top + (bot - top) * c
            # the lid is cheek skin mirrored up from below the eye: brows, lashes and hair can never be dragged over it
            low = ey + ry * 1.35 + np.clip(lid - yy, 0, None) * .5
            skin = cv2.remap(self.img, xx, low.astype(np.float32), cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE).astype(np.float32)
            under = self.img[int(min(H - 2, ey + ry * 1.3)):int(min(H, ey + ry * 2.1)) + 1, x0:x1].reshape(-1, 3)
            tone = np.median(under, axis=0).astype(np.float32)
            skin = tone + np.clip(skin - tone, -16, 16)
            skin *= (1 - .12 * np.clip((yy - top) / np.maximum(ry, 1), 0, 1))[..., None]
            a = (np.clip((yy - top) / 1.5, 0, 1) * np.clip((lid - yy) / 1.5, 0, 1) * (arc > .05))[..., None]
            roi = out[y0:y1, x0:x1].astype(np.float32)
            roi += (skin - roi) * a
            lash = np.exp(-((yy - lid) / max(1.6, ry * .07)) ** 2) * (arc > .12) * min(1, c * 1.4)
            roi *= (1 - .72 * lash)[..., None]
            out[y0:y1, x0:x1] = np.clip(roi, 0, 255).astype(np.uint8)

    def draw(self, out, t, jaw=0.0, lips=0.0):
        self._blink(out, t)                                               # eyes first: the mouth bends what is already painted, also when boxes overlap
        self._talk(out, jaw, lips)

    # ---- head -------------------------------------------------------------------
    def sway(self, mx, my, t, energy):
        """Extra displacement for the camera map: the head turns and nods around the neck, fading out into the background."""
        px, py = self.fx, self.my + self.chin
        d = np.sqrt(((mx - self.fx) / (self.rx * 1.2)) ** 2 + ((my - self.fy) / (self.ry * 1.2)) ** 2)
        w = 1 - smooth((d - .9) / .75)
        p = self.phase
        rot = math.radians(1.0 * math.sin(t * 1.1 + p[0]) + .7 * math.sin(t * 2.3 + p[1]) + 1.3 * energy * math.sin(t * 5.2 + p[2]))
        nod = self.ry * (.010 * math.sin(t * 1.7 + p[3]) + .026 * energy * math.sin(t * 6.1 + p[1]))
        side = self.rx * .022 * math.sin(t * .9 + p[2])
        return w * (rot * (my - py) + side), w * (-rot * (mx - px) + nod)
