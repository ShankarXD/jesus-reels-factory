"""Original score and sound effects made by code (no licences to clear), mixed under the voice."""
import json
import re
import subprocess
import wave
from pathlib import Path

import numpy as np

from ..config import ROOT
from ..errors import PermanentError

SR = 48000
ASSETS = ROOT / "assets"
# chords as scale steps above the key; minor keys for the darker moods
PROGRESSIONS = {"tender": [[(0, 4, 7), (9, 12, 16), (5, 9, 12), (7, 11, 14)], [(0, 4, 7), (5, 9, 12), (9, 12, 16), (5, 9, 12)]],
                "hopeful": [[(5, 9, 12), (7, 11, 14), (9, 12, 16), (12, 16, 19)], [(0, 4, 7), (7, 11, 14), (9, 12, 16), (5, 9, 12)]],
                "sorrowful": [[(9, 12, 16), (5, 9, 12), (0, 4, 7), (4, 7, 11)], [(9, 12, 16), (2, 5, 9), (5, 9, 12), (4, 7, 11)]],
                "tense": [[(9, 12, 16), (9, 14, 17), (5, 9, 12), (4, 8, 11)], [(9, 12, 16), (10, 14, 17), (9, 12, 16), (4, 8, 11)]]}
AMBIENT = {"wind", "rain", "fire", "crowd", "water", "birds"}


def _fade(x, a=.02, b=.02):
    n, m = min(len(x), int(a * SR)), min(len(x), int(b * SR))
    x = x.copy()
    if n:
        x[:n] *= np.linspace(0, 1, n).reshape(-1, *[1] * (x.ndim - 1))
    if m:
        x[-m:] *= np.linspace(1, 0, m).reshape(-1, *[1] * (x.ndim - 1))
    return x


def _add(dst, src, at):
    i = max(0, int(at * SR))
    n = min(len(src), len(dst) - i)
    if n > 0:
        dst[i:i + n] += src[:n]


def _noise(rng, n, lo, hi, tilt=0.0):
    f = np.fft.rfftfreq(n, 1 / SR)
    sp = np.fft.rfft(rng.standard_normal(n))
    sp *= (1 / (1 + (lo / np.maximum(f, 1)) ** 4)) * (1 / (1 + (f / hi) ** 4)) * np.maximum(f / lo, .05) ** tilt
    x = np.fft.irfft(sp, n)
    return x / (np.abs(x).max() + 1e-9)


def _swell(rng, n, every=2.5, lo=.35):
    k = max(3, int(n / SR / every) + 2)
    return np.interp(np.arange(n), np.linspace(0, n, k), rng.uniform(lo, 1, k))


def _hz(semi):
    return 440 * 2 ** ((semi - 69) / 12)


def _pluck(freq, dur, rng):
    """Felt-piano-like tone."""
    t = np.arange(int(dur * SR)) / SR
    x = sum(a * np.sin(2 * np.pi * freq * h * (1 + .0003 * h * h) * t) * np.exp(-t * (1.1 + .9 * h)) for h, a in ((1, 1), (2, .38), (3, .16), (4, .06)))
    return _fade(x * (1 - np.exp(-t * 160)), .002, .15)


def _pad(freq, dur, rng):
    t = np.arange(int(dur * SR)) / SR
    x = sum(a * np.sin(2 * np.pi * freq * m * t + rng.uniform(0, 6.3) + .12 * np.sin(2 * np.pi * .21 * t + rng.uniform(0, 6.3)))
            for m, a in ((.9985, .5), (1.0015, .5), (2.001, .16), (3.002, .05), (.5, .25)))
    return _fade(x, dur * .3, dur * .35)


def _reverb(x, rng, secs=2.6, wet=.34):
    n = int(secs * SR)
    m = 1 << int(np.ceil(np.log2(len(x) + n)))
    out = np.empty_like(x)
    for ch in range(2):
        ir = _noise(rng, n, 180, 5200) * np.exp(-np.arange(n) / SR * 2.4)
        ir /= np.sqrt((ir ** 2).sum())
        out[:, ch] = np.fft.irfft(np.fft.rfft(x[:, ch], m) * np.fft.rfft(ir, m), m)[:len(x)]
    return x * (1 - wet) + out * wet


def music(mood: str, dur: float, rng, key: int, bar: float) -> np.ndarray:
    prog = PROGRESSIONS[mood][rng.integers(len(PROGRESSIONS[mood]))]
    x = np.zeros((int((dur + 1) * SR), 2))
    pattern = rng.permutation([0, 1, 2, 1])
    for b in range(int(dur / bar) + 1):
        ch, at = prog[b % len(prog)], b * bar
        for j, s in enumerate(ch):
            p = _pad(_hz(key + s), bar * 1.45, rng) * .10
            _add(x, np.stack([p * (.75 - .2 * j), p * (.35 + .2 * j)], 1), at)
        _add(x, np.repeat((_pad(_hz(key + ch[0] - 12), bar * 1.3, rng) * .13)[:, None], 2, 1), at)
        steps = {"tender": 4, "hopeful": 8, "sorrowful": 3, "tense": 2}[mood]
        for i in range(steps):
            if rng.random() < .84:
                p = _pluck(_hz(key + 12 + ch[pattern[i % 4]] + (12 if mood == "hopeful" and i % 4 == 3 else 0)), 3.2, rng) * rng.uniform(.10, .17)
                pan = rng.uniform(.35, .65)
                _add(x, np.stack([p * (1 - pan), p * pan], 1) * 1.6, at + i * bar / steps + rng.uniform(0, .012))
        if mood == "tense":
            for o in (0, .32):
                t = np.arange(int(.5 * SR)) / SR
                _add(x, np.repeat((_fade(np.sin(2 * np.pi * (46 * t + 5 * (1 - np.exp(-t * 18)))) * np.exp(-t * 9), .003) * .32)[:, None], 2, 1), at + o)
    x = _reverb(x, rng)[:int(dur * SR)]
    return x / (np.sqrt((x ** 2).mean()) + 1e-9) * .1


def sfx(name: str, dur: float, rng) -> np.ndarray:
    n = int(dur * SR)
    t = np.arange(n) / SR
    if name == "wind":
        return _noise(rng, n, 120, 620) * _swell(rng, n, 1.8, .2)
    if name == "rain":
        return _noise(rng, n, 900, 9000) * .5 * _swell(rng, n, 4, .8)
    if name == "water":
        return _noise(rng, n, 220, 1500) * (.55 + .45 * np.sin(2 * np.pi * .23 * t + rng.uniform(0, 6)) ** 2)
    if name == "crowd":
        return sum(_noise(rng, n, f, f * 2.1) * _swell(rng, n, .35, .1) for f in (180, 330, 620, 1100)) / 3
    if name == "fire":
        x = _noise(rng, n, 70, 420) * .35
        for at in rng.uniform(0, dur, int(dur * 11)):
            _add(x, _fade(rng.standard_normal(300) * np.exp(-np.arange(300) / 60), 0, .002) * rng.uniform(.08, .4), at)
        return x
    if name == "birds":
        x = np.zeros(n)
        for at in rng.uniform(0, max(dur - .5, .1), max(1, int(dur * .9))):
            f0 = rng.uniform(2600, 4200)
            for k in range(rng.integers(2, 5)):
                s = np.arange(int(.09 * SR)) / SR
                _add(x, _fade(np.sin(2 * np.pi * (f0 * s + 5200 * s * s * rng.choice([-1, 1]))), .02, .04) * rng.uniform(.15, .4), at + k * .13)
        return x
    x = np.zeros(int(3.5 * SR))
    if name == "thunder":
        s = np.arange(len(x)) / SR
        return _noise(rng, len(x), 35, 190) * np.exp(-s * 1.2) * (1 - np.exp(-s * 25)) * 1.3
    if name in ("footsteps", "door", "coins", "heartbeat"):
        times = {"footsteps": np.arange(5) * .48, "door": [0, .2, .4], "coins": np.cumsum(rng.uniform(.04, .13, 7)), "heartbeat": [0, .27, 1, 1.27, 2, 2.27]}[name]
        for i, at in enumerate(times):
            s = np.arange(int(.35 * SR)) / SR
            if name == "footsteps":
                h = _noise(rng, len(s), 90, 900) * np.exp(-s * 26) * .6
            elif name == "door":
                h = np.sin(2 * np.pi * 135 * s) * np.exp(-s * 30) + _noise(rng, len(s), 200, 1500) * np.exp(-s * 60) * .5
            elif name == "coins":
                f = rng.uniform(3200, 5600)
                h = (np.sin(2 * np.pi * f * s) + .6 * np.sin(2 * np.pi * f * 1.51 * s)) * np.exp(-s * 24) * .3
            else:
                h = np.sin(2 * np.pi * 52 * s) * np.exp(-s * 17) * (1 if i % 2 == 0 else .65)
            _add(x, _fade(h, .001), at)
        return x
    s = np.arange(len(x)) / SR                          # chime
    return _fade(sum(a * np.sin(2 * np.pi * f * s) * np.exp(-s * k) for f, a, k in ((880, .4, 1.4), (1320, .25, 1.9), (2217, .12, 3))), .004)


def _load(path: Path) -> np.ndarray:
    p = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "f32le", "-ar", str(SR), "-ac", "2", "-"], capture_output=True)
    if p.returncode or not p.stdout:
        raise PermanentError(f"cannot read sound file {path.name}")
    return np.frombuffer(p.stdout, np.float32).reshape(-1, 2).astype(np.float64)


def _own(folder: str, name: str) -> list[Path]:
    return sorted(p for p in (ASSETS / folder).glob(f"{name}*") if p.suffix.lower() in (".mp3", ".wav", ".m4a", ".ogg", ".flac"))


def _score(timeline, scenes, seed) -> np.ndarray:
    rng, n = np.random.default_rng(seed), int(timeline.duration * SR) + 1
    span: dict[str, float] = {}
    for s, t in zip(scenes, timeline.scenes):
        span[s["mood"]] = span.get(s["mood"], 0) + t.duration
    files = _own("music", max(span, key=span.get))
    if files:
        x = _load(files[seed % len(files)])
        x = np.concatenate([x] * (n // len(x) + 1))[:n]
        return x / (np.sqrt((x ** 2).mean()) + 1e-9) * .1
    sections: list[list] = []                          # [mood, start]; short changes stay in the running section
    for s, t in zip(scenes, timeline.scenes):
        if not sections or (s["mood"] != sections[-1][0] and t.start - sections[-1][1] >= 9 and timeline.duration - t.start >= 6):
            sections.append([s["mood"], t.start])
    key, bar, x = 48 + int(rng.integers(0, 8)), rng.uniform(3.0, 3.9), np.zeros((n, 2))
    for i, (mood, at) in enumerate(sections):
        end = sections[i + 1][1] + 1.5 if i + 1 < len(sections) else timeline.duration
        _add(x, _fade(music(mood, end - at, rng, key, bar), 1.5 if i else .05, 1.5), at)
    return x


def _duck(voice: np.ndarray, low=.34) -> np.ndarray:
    """Music level over time: falls quickly before speech, comes back gently after it."""
    hop = SR // 100
    k = len(voice) // hop + 1
    on = np.sqrt((np.pad(voice, (0, k * hop - len(voice))).reshape(k, hop) ** 2).mean(1)) > .008
    on = np.convolve(on, np.ones(25), "same") > 0      # hold through the gaps between words, open 0.12 s early
    g, cur = np.empty(k), 1.0
    for i, v in enumerate(on):
        cur += ((low if v else 1.0) - cur) * (.16 if v else .035)
        g[i] = cur
    return np.interp(np.arange(len(voice)), np.arange(k) * hop, g)


def build_mix(cfg, timeline, scenes: list[dict], seed: int, out: Path) -> Path:
    with wave.open(str(timeline.voice_wav)) as f:
        voice = np.frombuffer(f.readframes(f.getnframes()), "<i2").astype(np.float64) / 32768
    n = len(voice)
    g = _duck(voice)[:, None]
    score = _score(timeline, scenes, seed)
    bed = np.zeros((n, 2))
    _add(bed, score, 0)
    bed *= g * .95
    rng, fx = np.random.default_rng(seed + 1), np.zeros((n, 2))
    for s, t in zip(scenes, timeline.scenes):
        for name in s.get("sfx", [])[:2]:
            own = _own("sfx", name)
            x = _load(own[seed % len(own)])[:int(max(t.duration + .4, 1) * SR)] if own else np.repeat(sfx(name, t.duration + .4, rng)[:, None], 2, 1)
            x = x / (np.abs(x).max() + 1e-9) * (.085 if name in AMBIENT else .20)
            _add(fx, _fade(x, .35 if name in AMBIENT else .003, .4 if name in AMBIENT else .1), t.start if name in AMBIENT else t.start + .12)
    mix = voice[:, None] + bed + fx * (.45 + .55 * g)
    mix = _fade(mix, .01, .9)
    mix = np.tanh(mix / max(1, np.abs(mix).max() * 1.02) * 1.0)
    raw = out.with_suffix(".raw.wav")
    with wave.open(str(raw), "wb") as f:
        f.setnchannels(2)
        f.setsampwidth(2)
        f.setframerate(SR)
        f.writeframes((np.clip(mix, -1, 1) * 32767).astype("<i2").tobytes())
    norm = f"loudnorm=I={cfg['render.loudness']}:TP=-1.5:LRA=11"
    p = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(raw), "-af", norm + ":print_format=json", "-f", "null", "-"], capture_output=True, text=True)
    m = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", p.stderr)      # newer FFmpeg versions print more lines after the numbers
    if not m:
        raise PermanentError(f"loudness measurement failed: {p.stderr[-200:]}")
    j = json.loads(m[-1])
    norm += f":measured_I={j['input_i']}:measured_TP={j['input_tp']}:measured_LRA={j['input_lra']}:measured_thresh={j['input_thresh']}:offset={j['target_offset']}"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(raw), "-af", norm, "-ar", str(SR), "-ac", "2", "-c:a", "pcm_s16le", str(out)], check=True)
    raw.unlink()
    return out
