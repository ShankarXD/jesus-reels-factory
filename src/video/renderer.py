"""FFmpeg assembly: crossfades, captions, sound, and an export that matches Meta's Reel specification."""
import subprocess
from pathlib import Path

import cv2
import numpy as np

from ..config import ROOT
from ..errors import PermanentError
from .depth_motion import H, W, cover
from .subtitle_generator import clean, header

FONTS = ROOT / "assets" / "fonts"


def ffmpeg(*args, timeout=1800) -> str:
    p = subprocess.run(["ffmpeg", "-y", "-hide_banner", "-v", "error", *map(str, args)], capture_output=True, text=True, timeout=timeout)
    if p.returncode:
        raise PermanentError(f"ffmpeg failed: {p.stderr[-500:]}")
    return p.stderr


def _esc(p: Path) -> str:
    return str(Path(p).resolve()).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def _ass(p: Path) -> str:
    return f"ass=filename='{_esc(p)}':fontsdir='{_esc(FONTS)}'"


def render(cfg, clips: list[Path], timeline, ass: Path, mix: Path, out: Path) -> Path:
    if len(clips) != len(timeline.scenes):
        raise PermanentError(f"{len(clips)} clips for {len(timeline.scenes)} scenes")
    fps, tr, d = cfg["render.fps"], cfg["render.transition"], timeline.duration
    args, graph = [], []
    for i, (c, s) in enumerate(zip(clips, timeline.scenes)):
        args += ["-i", c]
        graph.append(f"[{i}:v]fps={fps},settb=AVTB,format=yuv420p,trim=duration={s.duration + (tr if i < len(clips) - 1 else .2):.3f},setpts=PTS-STARTPTS[v{i}]")
    last = "v0"
    for i in range(1, len(clips)):
        graph.append(f"[{last}][v{i}]xfade=transition=fade:duration={tr}:offset={timeline.scenes[i].start:.3f}[x{i}]")
        last = f"x{i}"
    graph.append(f"[{last}]{_ass(ass)},fade=t=out:st={d - .45:.3f}:d=0.45,trim=duration={d:.3f},format=yuv420p[v]")
    ffmpeg(*args, "-i", mix, "-filter_complex", ";".join(graph), "-map", "[v]", "-map", f"{len(clips)}:a",
           "-c:v", "libx264", "-profile:v", "high", "-level", "4.2", "-preset", "veryfast", "-crf", cfg["render.crf"],
           "-maxrate", cfg["render.maxrate"], "-bufsize", "11M", "-r", fps, "-g", fps * 2, "-keyint_min", fps * 2, "-sc_threshold", 0, "-flags", "+cgop",
           "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
           "-c:a", "aac", "-b:a", "192k", "-ar", 48000, "-ac", 2, "-t", f"{d:.3f}", "-movflags", "+faststart", out)
    return out


def conform_clip(cfg, src: Path, out: Path, duration: float) -> Path:
    ffmpeg("-i", src, "-an", "-vf", f"scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,crop={W}:{H},setsar=1,fps={cfg['render.fps']},"
           f"tpad=stop_mode=clone:stop_duration={duration:.3f},trim=duration={duration:.3f},setpts=PTS-STARTPTS",
           "-c:v", "libx264", "-preset", "ultrafast", "-crf", 14, "-pix_fmt", "yuv420p", out)
    return out


def thumbnail(cfg, image: Path, title: str, out: Path, style: dict | None = None) -> Path:
    img = cover(cv2.imread(str(image)))
    shade = np.clip((np.linspace(0, 1, H) - .45) / .4, 0, 1)[:, None, None] * .62
    base, ass = out.with_suffix(".base.png"), out.with_suffix(".ass")
    cv2.imwrite(str(base), (img * (1 - shade)).astype(np.uint8))
    size = 128 if len(title) <= 34 else 108 if len(title) <= 54 else 88
    ass.write_text(header((style or cfg.caption_style(None))["font"]) + f"Dialogue: 0,0:00:00.00,0:00:05.00,Title,,0,0,0,,{{\\fs{size}}}{clean(title)}\n", encoding="utf-8")
    ffmpeg("-i", base, "-vf", _ass(ass), "-frames:v", 1, "-update", 1, "-q:v", 3, out)
    base.unlink()
    ass.unlink()
    return out
