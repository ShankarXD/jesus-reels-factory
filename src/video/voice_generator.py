"""Turns the script into one voice track plus exact scene and word timings. The voice drives the whole edit."""
import base64
import logging
import re
import subprocess
import wave
from pathlib import Path

import numpy as np

from ..database.models import SceneTiming, Timeline, Word
from ..errors import AuthError, PermanentError, QuotaError, TransientError

log = logging.getLogger("voice")
SR = 48000
LEAD, LINE_GAP, SCENE_PRE, SCENE_POST, TAIL = 0.15, 0.24, 0.10, 0.28, 1.1
SLOW = re.compile(r"whisper|sad|sorrow|grie|tender|gentl|quiet|soft|broken|slow|calm|solemn|weep|tired", re.I)
FAST = re.compile(r"urgen|panic|angr|shout|excit|desperat|mock|fear|breathless|rush", re.I)
PITCH = {"boy": 1.20, "girl": 1.10, "old_man": 0.96}      # Kokoro has adult voices only


# ---- providers: each returns (mono float audio, sample rate, exact word times or None) --------------------------------
class KokoroVoice:
    name = "kokoro"
    _engine = None

    def __init__(self, cfg, http):
        self.cfg = cfg

    def speak(self, text, voice, slot, emotion):
        if KokoroVoice._engine is None:
            model = self.cfg.model_dir / "kokoro-v1.0.int8.onnx"
            if not model.exists():
                raise PermanentError("the Kokoro voice model is missing; `generate` downloads it")
            from kokoro_onnx import Kokoro
            KokoroVoice._engine = Kokoro(str(model), str(self.cfg.model_dir / "voices-v1.0.bin"))
        speed = self.cfg["voice.speed"] * (0.95 if SLOW.search(emotion) else 1.05 if FAST.search(emotion) else 1)
        audio, sr = KokoroVoice._engine.create(text, voice=voice, speed=speed, lang="en-gb" if voice[0] == "b" else "en-us")
        p = PITCH.get(slot, 1)
        return (_ffmpeg(audio, sr, f"asetrate={int(sr * p)},aresample={sr},atempo={1 / p:.4f}", sr) if p != 1 else audio), sr, None


class GeminiVoice:
    """Free acted voices. The whole conversation is performed in one request per pair of speakers, so people react to each other."""
    name = "gemini"
    URL = "https://generativelanguage.googleapis.com/v1beta/interactions"

    def __init__(self, cfg, http):
        self.cfg, self.http, self.key = cfg, http, cfg.env("GEMINI_API_KEY", True)

    def perform(self, lines, voice_of) -> list[tuple]:
        people, out = list(dict.fromkeys(ln["speaker"] for ln in lines)), [None] * len(lines)
        for k in range(0, len(people), 2):
            pair = people[k:k + 2]
            idx = [i for i, ln in enumerate(lines) if ln["speaker"] in pair]
            audio, sr = self._request([lines[i] for i in idx], pair, voice_of)
            for i, part in zip(idx, split_takes(audio, sr, [lines[i]["text"] for i in idx])):
                out[i] = (part, sr)
        return out

    def _request(self, lines, pair, voice_of):
        turns = [{"type": "text", "text": ln["text"] + " <short pause>",
                  "annotations": [{"type": "speech_metadata", "speaker": ln["speaker"], "style": f"{ln.get('emotion') or 'natural'}, real film dialogue, not read aloud"}]} for ln in lines]
        last: Exception = QuotaError("no Gemini voice model configured")
        for m in self.cfg["voice.gemini_models"]:
            try:
                d = self.http.request("gemini", f"tts:{m}", "POST", self.URL, headers={"x-goog-api-key": self.key}, retries=1, json={
                    "model": m, "input": [{"type": "user_input", "content": turns}],
                    "generation_config": {"speech_config": {"speakers": [{"speaker": p, "voice": voice_of[p]} for p in pair]}}}).json()
                data = next((c["data"] for st in d.get("steps", []) for c in st.get("content", []) if c.get("data")), None)
                if data:
                    return _decode(base64.b64decode(data)), SR
                last = TransientError("gemini returned no audio")
            except subprocess.CalledProcessError:
                last = TransientError("gemini returned unreadable audio")
            except (QuotaError, TransientError, PermanentError) as e:
                last = e if not isinstance(e, PermanentError) else TransientError(str(e))      # retired model or changed API: free voice takes over
        raise last


def split_takes(audio, sr, texts: list[str]) -> list[np.ndarray]:
    """Cuts one recording into its lines at the pauses that best fit how long each line should be."""
    if len(texts) == 1:
        return [audio]
    e = _envelope(audio, sr)
    a, b = _edges(audio, sr)
    quiet, gaps, i = e < max(e.max() * .05, 1e-4), [], int(a * 100)
    while i < int(b * 100):
        j = i
        while j < len(quiet) and quiet[j]:
            j += 1
        if j - i >= 12:
            gaps.append(((i + j) / 200, (j - i) / 100))
        i = max(j, i + 1)
    if len(gaps) < len(texts) - 1:
        raise TransientError("the recording could not be split into lines")
    size = np.array([len(t) + 8 for t in texts], float)
    want = size / size.sum() * (b - a - sum(g[1] for g in sorted(gaps, key=lambda g: -g[1])[:len(texts) - 1]))
    marks = [(a, 0)] + gaps + [(b, 0)]
    best = {0: (0.0, [0])}                              # last cut used -> (cost, cuts), one text at a time
    for n, w in enumerate(want):
        nxt = {}
        for p, (cost, path) in best.items():
            for q in range(p + 1, len(marks)):
                if (q == len(marks) - 1) != (n == len(want) - 1):
                    continue
                dur = marks[q][0] - marks[q][1] / 2 - marks[p][0] - marks[p][1] / 2
                c = cost + abs(np.log(max(dur, .05) / max(w, .05))) - .5 * min(marks[q][1], .8)
                if q not in nxt or c < nxt[q][0]:
                    nxt[q] = (c, path + [q])
        best = nxt
    if not best:
        raise TransientError("the recording could not be split into lines")
    path = min(best.values(), key=lambda x: x[0])[1]
    parts = [audio[int(marks[p][0] * sr):int(marks[q][0] * sr)] for p, q in zip(path, path[1:])]
    for part, w in zip(parts, want):
        s0, s1 = _edges(part, sr)
        if not .35 < (s1 - s0) / w < 2.6:
            raise TransientError("the recording does not match the script")
    return [part[int(max(0, _edges(part, sr)[0] - .03) * sr):int((_edges(part, sr)[1] + .06) * sr)] for part in parts]


class ElevenLabsVoice:
    name = "elevenlabs"

    def __init__(self, cfg, http):
        self.cfg, self.http, self.key = cfg, http, cfg.env("ELEVENLABS_API_KEY", True)

    def speak(self, text, voice, slot, emotion):
        r = self.http.request("elevenlabs", "tts", "POST", f"https://api.elevenlabs.io/v1/text-to-speech/{voice}/with-timestamps",
                              headers={"xi-api-key": self.key}, params={"output_format": "mp3_44100_128"}, units=len(text),
                              json={"text": text, "model_id": self.cfg["voice.elevenlabs_model"]}).json()
        audio, al = _decode(base64.b64decode(r["audio_base64"])), r.get("alignment")
        times = None
        if al and "".join(al["characters"]) == text:
            times = [(al["character_start_times_seconds"][m.start()], al["character_end_times_seconds"][m.end() - 1])
                     for m in re.finditer(r"\S+", text)]
        return audio, SR, times


PROVIDERS = {p.name: p for p in (KokoroVoice, GeminiVoice, ElevenLabsVoice)}


# ---- audio helpers ----------------------------------------------------------------------------------------------------
def _ffmpeg(audio, sr, chain, out_sr=SR) -> np.ndarray:
    p = subprocess.run(["ffmpeg", "-v", "error", "-f", "f32le", "-ar", str(sr), "-ac", "1", "-i", "-", "-af", chain,
                        "-f", "f32le", "-ar", str(out_sr), "-ac", "1", "-"], input=np.asarray(audio, np.float32).tobytes(), capture_output=True, check=True)
    return np.frombuffer(p.stdout, np.float32)


def _decode(data: bytes) -> np.ndarray:
    p = subprocess.run(["ffmpeg", "-v", "error", "-i", "-", "-f", "f32le", "-ar", str(SR), "-ac", "1", "-"], input=data, capture_output=True, check=True)
    return np.frombuffer(p.stdout, np.float32)


def _envelope(a, sr, hop=0.01) -> np.ndarray:
    n = int(sr * hop)
    k = len(a) // n
    return np.sqrt((a[:k * n].reshape(k, n) ** 2).mean(1) + 1e-12) if k else np.zeros(1)


def _edges(a, sr) -> tuple[float, float]:
    e = _envelope(a, sr)
    on = np.flatnonzero(e > max(e.max() * 0.03, 1e-4))
    return (on[0] * 0.01, (on[-1] + 1) * 0.01) if len(on) else (0.0, len(a) / sr)


def word_times(text: str, audio, sr) -> list[tuple[float, float]]:
    """Shares the line's time between words by length, pinned to the real pauses when they match the punctuation."""
    words = text.split()
    start, end = _edges(audio, sr)
    breaks = [i for i, w in enumerate(words[:-1]) if re.search(r"[.,;:?!\u2014\u2026-]['\"\u201d\u2019]?$", w)]
    e = _envelope(audio, sr)
    quiet, runs, i = e < max(e.max() * 0.045, 1e-4), [], int(start * 100)
    while i < min(len(quiet), int(end * 100)):
        j = i
        while j < len(quiet) and quiet[j]:
            j += 1
        if j - i >= 9:
            runs.append((i / 100, j / 100))
        i = max(j, i + 1)
    if len(runs) > len(breaks):                       # keep the longest pauses, in order
        runs = sorted(sorted(runs, key=lambda r: r[0] - r[1])[:len(breaks)])
    if len(runs) != len(breaks):
        breaks, runs = [], []
    out, lo, t = [], 0, start
    for b, (qs, qe) in zip(breaks + [len(words) - 1], runs + [(end, end)]):
        seg = words[lo:b + 1]
        w = np.array([len(re.sub(r"\W", "", x)) + 1.6 for x in seg], float)
        edge = t + np.concatenate([[0], np.cumsum(w / w.sum())]) * max(qs - t, 0.05 * len(seg))
        out += [(float(p), float(q)) for p, q in zip(edge, edge[1:])]
        lo, t = b + 1, qe
    return out


# ---- timeline ---------------------------------------------------------------------------------------------------------
def cast_voices(table: dict, voices: dict[str, str], speakers: list[str]) -> dict[str, str]:
    """'man:17' takes voice 17 of the men's list (wrapping around). Two people in one story never share a voice if it can be avoided."""
    orders, owner = {}, {}
    for who in dict.fromkeys(speakers):
        slot, _, n = voices.get(who, "narrator").partition(":")
        pool = table.get(slot) or table.get("narrator") or ""
        pool = pool if isinstance(pool, list) else [pool]
        k = int(n or 0) % len(pool)
        orders[who] = pool[k:] + pool[:k]

    def seat(who, tried):
        for v in orders[who]:
            if v not in owner:
                owner[v] = who
                return True
        for v in orders[who]:                          # all taken: ask an owner with a longer list to move
            if v not in tried:
                tried.add(v)
                if seat(owner[v], tried):
                    owner[v] = who
                    return True
        return False
    for who in orders:
        seat(who, set())
    mine = {who: v for v, who in owner.items()}
    return {who: mine.get(who, order[0]) for who, order in orders.items()}


def _synth(cls, cfg, http, scenes, voices):
    tts, table, out = cls(cfg, http), cfg[f"voice.{cls.name}"], []
    lines = [ln for s in scenes for ln in s["lines"]]
    chosen = cast_voices(table, voices, [ln["speaker"] for ln in lines])
    if missing := [k for k, v in chosen.items() if not v]:
        raise AuthError(f"voice.{cls.name} has no voice ID for {', '.join(missing)} in config/settings.yaml")
    ready = tts.perform(lines, chosen) if hasattr(tts, "perform") else None
    for s in scenes:
        for ln in s["lines"]:
            slot = voices.get(ln["speaker"], "narrator").partition(":")[0]
            if ready:
                audio, sr = ready[len(out)]
                if len(audio) < sr * 0.15 or np.abs(audio).max() < 0.005:
                    raise TransientError(f"{cls.name} returned silence for a line")
                out.append((ln, audio, sr, word_times(ln["text"], audio, sr)))
                continue
            voice = chosen[ln["speaker"]]
            audio, sr, times = tts.speak(ln["text"], voice, slot, ln.get("emotion", ""))
            if len(audio) < sr * 0.15 or np.abs(audio).max() < 0.005:
                raise TransientError(f"{cls.name} returned silence for a line")
            out.append((ln, audio, sr, times or word_times(ln["text"], audio, sr)))
    return out


def _hold(s) -> float:
    """Silence after the lines; a shot without lines lasts as long as its silence."""
    return min(1.2 if s["lines"] else 3.0, max(0 if s["lines"] else 1.0, s.get("silence_after", 0)))


def build_timeline(cfg, http, scenes: list[dict], voices: dict[str, str], work: Path) -> Timeline:
    cls = PROVIDERS.get(cfg["voice.provider"])
    if not cls:
        raise PermanentError(f"unknown voice.provider {cfg['voice.provider']}")
    try:
        spoken = _synth(cls, cfg, http, scenes, voices)
    except (QuotaError, TransientError) as e:
        if cls is KokoroVoice:
            raise
        log.warning("%s unavailable (%s): the whole Reel uses Kokoro instead", cls.name, e)
        cls = KokoroVoice                              # never mix two narrators inside one Reel
        spoken = _synth(cls, cfg, http, scenes, voices)

    pauses = LEAD + TAIL + sum(SCENE_PRE + SCENE_POST + _hold(s) +
                               LINE_GAP * max(0, len(s["lines"]) - 1) for s in scenes)
    talk = sum(len(a) / sr for _, a, sr, _ in spoken)
    lo, hi = cfg["story.duration"]
    tempo = 1.0
    if talk + pauses > hi or talk + pauses < lo:
        target = (hi - 1 if talk + pauses > hi else lo + 1) - pauses
        tempo = float(np.clip(talk / max(target, 1), 0.92, 1.08))

    t, k, timings, words, placed, it = LEAD, 0, [], [], [], iter(spoken)
    for n, s in enumerate(scenes):
        begin = 0.0 if n == 0 else t
        t += SCENE_PRE
        for i, _ in enumerate(s["lines"]):
            ln, audio, sr, times = next(it)
            a = _ffmpeg(audio, sr, f"highpass=f=65,atempo={tempo:.4f},aresample={SR}")
            loud = _envelope(a, SR)
            a = a * min(0.11 / max(np.sqrt((loud[loud > loud.max() * 0.1] ** 2).mean()), 1e-4), 0.89 / max(np.abs(a).max(), 1e-4))
            placed.append((t, a))
            words += [Word(w, round(t + p / tempo, 3), round(t + q / tempo, 3), k, ln["speaker"])
                      for w, (p, q) in zip(ln["text"].split(), times)]
            t += len(a) / SR + (LINE_GAP if i < len(s["lines"]) - 1 else 0)
            k += 1
        t += SCENE_POST + _hold(s) + (TAIL if n == len(scenes) - 1 else 0)
        timings.append(SceneTiming(round(begin, 3), round(t - begin, 3)))
    track = np.zeros(int(t * SR) + 1, np.float32)
    for at, a in placed:
        i = int(at * SR)
        a = a[:len(track) - i]
        track[i:i + len(a)] += a
    out = work / "voice.wav"
    with wave.open(str(out), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(SR)
        f.writeframes((np.clip(track, -1, 1) * 32767).astype("<i2").tobytes())
    log.info("voice %.1fs by %s, tempo %.2f", t, cls.name, tempo)
    return Timeline(timings, words, out, round(t, 3), cls.name, {"tempo": round(tempo, 3)})
