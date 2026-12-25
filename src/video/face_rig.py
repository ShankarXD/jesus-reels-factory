"""Finds mouths and eyes in painted pictures with one free vision request per Reel, then checks and refines every point."""
import base64
import logging

import cv2
import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from ..errors import AuthError, FactoryError
from .video_provider import small_jpeg

log = logging.getLogger("rig")


class Point(BaseModel):
    model_config = ConfigDict(extra="forbid")
    x: int = Field(description="0 = left edge, 1000 = right edge")
    y: int = Field(description="0 = top edge, 1000 = bottom edge")


class Face(BaseModel):
    model_config = ConfigDict(extra="forbid")
    character: str = Field(description="the key given for this person")
    mouth_left: Point = Field(description="lip corner nearest the left edge of the picture")
    mouth_right: Point
    mouth_center: Point = Field(description="middle of the line where the lips meet")
    chin: Point = Field(description="lowest point of the jaw; with a beard, the bottom of the beard's main mass at most 1.5 mouth widths below the lips")
    left_eye_top_left: Point = Field(description="box around the visible eyeball nearest the left edge of the picture, without the brow")
    left_eye_bottom_right: Point
    right_eye_top_left: Point
    right_eye_bottom_right: Point
    head_top_left: Point = Field(description="box around the whole head with hair")
    head_bottom_right: Point
    confidence: int = Field(description="0-10. Low if turned away, covered, or the mouth is hidden")


class Picture(BaseModel):
    model_config = ConfigDict(extra="forbid")
    index: int
    faces: list[Face]


class Rigs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pictures: list[Picture]


PROMPT = ("These are {n} stills from one animated film, in order, index 0 to {last}. For every clearly visible front or three-quarter face, return precise points in "
          "coordinates of that picture (0-1000 on both axes). Accuracy matters: the points drive a mouth animation. People to look for, per picture:\n{who}")


ZOOM = ("These are {n} enlarged heads from an animated film, index 0 to {last}, one main face in each. Return exactly one face per picture with very precise points "
        "(0-1000 on both axes of that picture). The eye boxes must tightly enclose the visible white and iris of each eye, not the brow or the bags under it. "
        "The mouth points lie on the line where the lips meet, also inside a beard. Give confidence 0 if an eye or the mouth is hidden. Character keys, in order: {keys}")


def crop_box(rig: dict, W: int, H: int) -> tuple[int, int, int, int]:
    fx, fy, rx, ry = rig["face"]
    r = max(rx * W, ry * H) * 1.18
    cx, cy = fx * W, fy * H
    return int(max(0, cx - r)), int(max(0, cy - r)), int(min(W, cx + r)), int(min(H, cy + r))


def back(rig: dict, box, W: int, H: int) -> dict:
    """From fractions of the enlarged head to fractions of the whole picture."""
    x0, y0, x1, y1 = box
    w, h = (x1 - x0) / W, (y1 - y0) / H
    m, f = rig["mouth"], rig["face"]
    return {**rig, "mouth": [x0 / W + m[0] * w, y0 / H + m[1] * h, m[2] * w, m[3]], "chin": y0 / H + rig["chin"] * h,
            "eyes": [[x0 / W + e[0] * w, y0 / H + e[1] * h, e[2] * w, e[3] * h] for e in rig["eyes"]], "face": [x0 / W + f[0] * w, y0 / H + f[1] * h, f[2] * w, f[3] * h]}


def to_rig(f: Face, square=False) -> dict | None:
    p = {k: (v["x"] / 1000, v["y"] / 1000) for k, v in f.model_dump().items() if isinstance(v, dict)}
    (lx, ly), (rx, ry), (cx, cy) = p["mouth_left"], p["mouth_right"], p["mouth_center"]
    w = rx - lx
    eyes = [((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, (b[0] - a[0]) / 2, (b[1] - a[1]) / 2) for a, b in
            ((p["left_eye_top_left"], p["left_eye_bottom_right"]), (p["right_eye_top_left"], p["right_eye_bottom_right"]))]
    a, b = p["head_top_left"], p["head_bottom_right"]
    head = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, (b[0] - a[0]) / 2, (b[1] - a[1]) / 2)
    ok = (f.confidence >= 5 and all(-.05 <= v <= 1.05 for q in p.values() for v in q) and 0 < cx < 1 and 0 < cy < 1 and .012 < w < .7 and head[2] > .03 and head[3] > .02 and cy < p["chin"][1] <= b[1] + .08
          and a[0] <= cx <= b[0] and all(e[1] < cy and .002 < e[2] < .3 and .001 < e[3] < .25 for e in eyes))
    if not ok:
        return None
    deg = float(np.degrees(np.arctan2((ry - ly) * (1 if square else 16), w * (1 if square else 9))))
    return {"key": f.character, "mouth": [cx, cy, w, deg if abs(deg) < 30 else 0], "chin": p["chin"][1], "eyes": [list(e) for e in eyes], "face": list(head)}


def refine(gray: np.ndarray, rig: dict) -> dict:
    """Snaps the mouth line to the dark line between the lips, if a clear one is close to the reported place."""
    H, W = gray.shape
    x, y, w, deg = rig["mouth"]
    pw, reach = w * W, max(3, int(w * W * .16))
    us = np.linspace(-.36 * pw, .36 * pw, 41, dtype=np.float32)
    vs = np.arange(-reach * 2, reach * 2 + 1, dtype=np.float32)
    c, s = np.cos(np.radians(deg)), np.sin(np.radians(deg))
    uu, vv = np.meshgrid(us, vs)
    p = cv2.remap(gray, (x * W + uu * c - vv * s).astype(np.float32), (y * H + uu * s + vv * c).astype(np.float32), cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    row = cv2.GaussianBlur(p.astype(np.float32).mean(1)[:, None], (1, 5), 0)[:, 0]
    k = max(2, int(pw * .05))
    ridge = np.full(len(row), -99.0)
    ridge[k:-k] = np.minimum(row[: -2 * k], row[2 * k:]) - row[k:-k]
    ridge[np.abs(vs) > reach] = -99
    ridge -= np.abs(vs) / reach * 2
    i = int(ridge.argmax())
    if ridge[i] > 5:
        rig["mouth"][1] = y + float(vs[i]) * c / H
    return rig


def find(cfg, llm, pictures: list, scenes: list[dict], cast: dict) -> list[list[dict]]:
    """One list of rigs per picture. Empty lists simply mean 'camera movement only': a Reel never fails because of this."""
    out = [[] for _ in pictures]
    if not cfg["motion.talking_faces"] or not hasattr(llm, "vision"):
        return out
    source = [(s.get("same_picture_as") or i + 1) - 1 for i, s in enumerate(scenes)]
    fresh = sorted(set(source))
    scenes, pictures = [scenes[i] for i in fresh], [pictures[i] for i in fresh]
    who = "\n".join(f"{i}: " + ("; ".join(f"{k} = {cast[k]['name']}, {cast[k]['visual_dna'][:110]}" for k in s["characters"] if k in cast) or "nobody") for i, s in enumerate(scenes))
    try:
        r = llm.vision(Rigs, PROMPT.format(n=len(pictures), last=len(pictures) - 1, who=who), [base64.b64encode(small_jpeg(p, 1024, 88)).decode() for p in pictures])
    except AuthError:
        raise
    except FactoryError as e:
        log.warning("no talking faces in this Reel: %s", str(e)[:200])
        return out
    found = [[] for _ in pictures]
    imgs, heads = [cv2.imread(str(p)) for p in pictures], []
    for pic in r.pictures:
        if 0 <= pic.index < len(pictures):
            for f in pic.faces:
                if f.character in scenes[pic.index]["characters"] and (rig := to_rig(f)):
                    heads.append((pic.index, rig))
    if heads:
        shots = []
        for n, rig in heads:
            x0, y0, x1, y1 = crop_box(rig, imgs[n].shape[1], imgs[n].shape[0])
            shots.append(base64.b64encode(cv2.imencode(".jpg", cv2.resize(imgs[n][y0:y1, x0:x1], (640, round(640 * (y1 - y0) / (x1 - x0))), interpolation=cv2.INTER_CUBIC), [1, 90])[1]).decode())
        try:
            z = llm.vision(Rigs, ZOOM.format(n=len(heads), last=len(heads) - 1, keys=", ".join(rig["key"] for _, rig in heads)), shots)
        except AuthError:
            raise
        except FactoryError as e:
            log.warning("no precise points, faces stay still: %s", str(e)[:160])
            z = Rigs(pictures=[])
        for pic in z.pictures:
            if 0 <= pic.index < len(heads) and pic.faces:
                n, first = heads[pic.index]
                H, W = imgs[n].shape[:2]
                if fine := to_rig(pic.faces[0], square=True):
                    fine = back({**fine, "key": first["key"]}, crop_box(first, W, H), W, H)
                    if abs(fine["mouth"][0] - first["mouth"][0]) < first["face"][2] and abs(fine["mouth"][1] - first["mouth"][1]) < first["face"][3] * .8:
                        found[n].append(refine(cv2.cvtColor(imgs[n], cv2.COLOR_BGR2GRAY), fine))
    log.info("faces found: %s", ["+".join(r["key"] for r in f) or "-" for f in found])
    return [found[fresh.index(i)] for i in source]
