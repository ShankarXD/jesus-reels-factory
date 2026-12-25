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


def to_rig(f: Face) -> dict | None:
    p = {k: (v["x"] / 1000, v["y"] / 1000) for k, v in f.model_dump().items() if isinstance(v, dict)}
    (lx, ly), (rx, ry), (cx, cy) = p["mouth_left"], p["mouth_right"], p["mouth_center"]
    w = rx - lx
    eyes = [((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, (b[0] - a[0]) / 2, (b[1] - a[1]) / 2) for a, b in
            ((p["left_eye_top_left"], p["left_eye_bottom_right"]), (p["right_eye_top_left"], p["right_eye_bottom_right"]))]
    a, b = p["head_top_left"], p["head_bottom_right"]
    head = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, (b[0] - a[0]) / 2, (b[1] - a[1]) / 2)
    ok = (f.confidence >= 5 and all(-.05 <= v <= 1.05 for q in p.values() for v in q) and 0 < cx < 1 and 0 < cy < 1 and .012 < w < .6 and head[2] > .03 and head[3] > .02 and cy < p["chin"][1] <= b[1] + .08
          and a[0] <= cx <= b[0] and all(e[1] < cy and .002 < e[2] < .2 and .001 < e[3] < .12 for e in eyes))
    if not ok:
        return None
    deg = float(np.degrees(np.arctan2((ry - ly) * 16, w * 9)))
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
    for pic in r.pictures:
        if 0 <= pic.index < len(pictures):
            gray = cv2.imread(str(pictures[pic.index]), cv2.IMREAD_GRAYSCALE)
            found[pic.index] = [refine(gray, rig) for f in pic.faces if f.character in scenes[pic.index]["characters"] and (rig := to_rig(f))]
    return [found[fresh.index(i)] for i in source]
