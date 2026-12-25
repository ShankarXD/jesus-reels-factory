"""Measures the finished file. Nothing reaches the publishing queue without passing here."""
import json
import re
import subprocess
from fractions import Fraction
from pathlib import Path

from ..errors import ContentRejected


def probe(video: Path) -> dict:
    p = subprocess.run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(video)], capture_output=True, text=True)
    if p.returncode or not p.stdout.strip():
        raise ContentRejected(f"the video cannot be opened: {p.stderr[-200:]}")
    return json.loads(p.stdout)


def _sum(pattern: str, text: str) -> list[float]:
    return [float(x) for x in re.findall(pattern, text)]


def validate(cfg, video: Path, timeline, expected_scenes: int, reused_scenes: int) -> dict:
    info, bad = probe(video), []
    v = next((s for s in info.get("streams", []) if s["codec_type"] == "video"), None)
    a = next((s for s in info.get("streams", []) if s["codec_type"] == "audio"), None)
    if not v:
        raise ContentRejected("the file has no video stream")
    dur, fps = float(info["format"]["duration"]), float(Fraction(v["avg_frame_rate"]))
    if "mp4" not in info["format"]["format_name"] or v["codec_name"] != "h264" or v["pix_fmt"] != "yuv420p":
        bad.append(f"wrong format: {info['format']['format_name']} / {v['codec_name']} / {v['pix_fmt']}")
    if (v["width"], v["height"]) != (1080, 1920):
        bad.append(f"wrong size {v['width']}x{v['height']}, expected 1080x1920")
    if not 23.9 <= fps <= 60:
        bad.append(f"frame rate {fps:.1f} is outside 24-60")
    lo, hi = cfg["story.hard_duration"]
    if not lo <= dur <= hi:
        bad.append(f"duration {dur:.1f}s is outside {lo}-{hi}s")
    if abs(dur - timeline.duration) > .35:
        bad.append(f"video is {dur:.1f}s but the soundtrack plan is {timeline.duration:.1f}s")

    # One full decode finds corruption, black or frozen pictures and the sound level together.
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-i", str(video), "-vf",
           "fps=5,scale=180:-2,blackdetect=d=0.6:pix_th=0.06:pic_th=0.97,freezedetect=n=-62dB:d=3.5"]
    p = subprocess.run(cmd + (["-af", "volumedetect,silencedetect=n=-50dB:d=3"] if a else []) + ["-f", "null", "-"], capture_output=True, text=True)
    err = p.stderr
    if p.returncode or re.search(r"Error while decoding|Invalid data|corrupt|error decoding|concealing", err, re.I):
        bad.append("the file contains corrupted frames")
    black, frozen = sum(_sum(r"black_duration:([\d.]+)", err)), sum(_sum(r"freeze_duration: ([\d.]+)", err))
    if black > 1:
        bad.append(f"{black:.1f}s of black picture")
    if frozen or "freeze_start" in err:
        bad.append(f"the picture freezes ({frozen:.1f}s)")
    vol = (_sum(r"mean_volume: (-?[\d.]+)", err) or [-99])[0]
    if not a or a["codec_name"] != "aac":
        bad.append("there is no AAC sound")
    elif vol < -35 or "silence_start" in err:
        bad.append(f"the sound is missing or silent in places (mean {vol} dB)")

    w = timeline.words
    if not w:
        bad.append("there are no captions")
    elif w[0].start < 0 or w[-1].end > dur + .05 or any(y.start < x.start - .001 or x.end <= x.start for x, y in zip(w, w[1:])):
        bad.append("captions do not line up with the sound")
    if len(timeline.scenes) != expected_scenes:
        bad.append(f"{len(timeline.scenes)} of {expected_scenes} scenes are present")
    if reused_scenes > 1:
        bad.append(f"{reused_scenes} scenes reuse another scene's picture")
    if bad:
        raise ContentRejected("video failed quality control: " + "; ".join(bad))
    return {"duration": round(dur, 2), "width": v["width"], "height": v["height"], "fps": round(fps, 2), "bytes": Path(video).stat().st_size,
            "mean_volume_db": vol, "scenes": expected_scenes, "reused_scenes": reused_scenes, "voice": timeline.provider, "words": len(w)}
