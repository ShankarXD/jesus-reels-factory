import os
import shutil
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest

from src.config import Config
from src.database.models import SceneTiming, Timeline, Word
from src.errors import ContentRejected, QuotaError
from src.quality import video_validator
from src.video import audio_library, depth_motion, renderer, subtitle_generator
from src.video import voice_generator as vg

MODELS = Path(os.environ.get("MODEL_DIR", "/tmp/models"))
needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is not installed")
needs_kokoro = pytest.mark.skipif(not (MODELS / "kokoro-v1.0.int8.onnx").exists(), reason="voice model not downloaded")


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("MODEL_DIR", str(tmp_path / "none"))
    return Config({"voice.provider": "kokoro", "render.fps": 24, "story.duration": [4, 9], "story.hard_duration": [3, 12]})


class FakeVoice:
    name = "kokoro"
    def __init__(self, cfg, http): pass

    def speak(self, text, voice, slot, emotion):
        n = int(24000 * .32 * len(text.split()))
        t = np.arange(n) / 24000
        return (np.sin(2 * np.pi * 180 * t) * .3 * (1 + np.sin(2 * np.pi * 3 * t)) / 2).astype(np.float32), 24000, None


def scenes():
    def s(text, who, mood, camera, sfx, quiet=0):
        return {"lines": [{"speaker": who, "text": text, "emotion": "calm"}], "silence_after": quiet, "mood": mood, "camera": camera, "sfx": sfx}
    return [s("The boy hid the bread.", "narrator", "tense", "push_in", ["wind", "door"]),
            s("Who are you, child?", "jesus", "hopeful", "orbit_left", ["chime"], .8)]


@pytest.fixture
def timeline(cfg, tmp_path, monkeypatch):
    monkeypatch.setitem(vg.PROVIDERS, "kokoro", FakeVoice)
    return vg.build_timeline(cfg, None, scenes(), {"narrator": "narrator", "jesus": "jesus"}, tmp_path)


def test_word_times_pin_to_pauses():
    sr = 1000
    tone = np.sin(np.arange(1000) * .9).astype(np.float32)
    w = vg.word_times("Stop now, please wait here", np.concatenate([tone, np.zeros(500, np.float32), tone]), sr)
    assert len(w) == 5 and abs(w[1][1] - 1.0) < .05 and abs(w[2][0] - 1.5) < .05
    assert all(b[0] >= a[0] for a, b in zip(w, w[1:]))


@needs_ffmpeg
def test_timeline_is_contiguous(timeline):
    a, b = timeline.scenes
    assert a.start == 0 and abs(a.start + a.duration - b.start) < .01 and abs(b.start + b.duration - timeline.duration) < .01
    assert [w.line for w in timeline.words] == [0] * 5 + [1] * 4 and timeline.words[-1].end <= timeline.duration


@needs_ffmpeg
def test_quota_falls_back_for_the_whole_reel(cfg, tmp_path, monkeypatch):
    calls = []

    class Limited(FakeVoice):
        name = "gemini"
        def speak(self, *a):
            calls.append(a)
            if len(calls) == 2:
                raise QuotaError("daily limit")
            return super().speak(*a)
    monkeypatch.setitem(vg.PROVIDERS, "gemini", Limited)
    monkeypatch.setattr(vg, "KokoroVoice", FakeVoice)
    cfg.set("voice.provider", "gemini")
    assert vg.build_timeline(cfg, None, scenes(), {"narrator": "narrator", "jesus": "jesus"}, tmp_path).provider == "kokoro"


def test_captions(cfg, tmp_path):
    words = [Word(w, i * .3, i * .3 + .3, 0, "narrator") for i, w in enumerate("He {opened} the old door, and nobody was there.".split())]
    tl = Timeline([SceneTiming(0, 5)], words, tmp_path / "x.wav", 5)
    text = subtitle_generator.write_ass(cfg, tl, tmp_path / "a.ass", "Part 2", "To be continued").read_text()
    assert text.count(",Cap,,") == len(words) and "PART 2" in text and "TO BE CONTINUED" in text and "(opened)" in text
    assert all(len(g) <= 4 for g in subtitle_generator.chunks(words))


@needs_ffmpeg
def test_whole_render_and_quality_control(cfg, timeline, tmp_path):
    import cv2
    rng = np.random.default_rng(1)
    pic = tmp_path / "p.png"
    cv2.imwrite(str(pic), cv2.resize(rng.integers(0, 255, (16, 9, 3), np.uint8), (360, 640), interpolation=cv2.INTER_CUBIC))
    tr, sc = cfg["render.transition"], scenes()
    a = depth_motion.render_clip(cfg, pic, tmp_path / "a.mp4", timeline.scenes[0].duration + tr + .1, "orbit_left", "tense", 1)
    short = depth_motion.render_clip(cfg, pic, tmp_path / "s.mp4", 1.0, "push_in", "hopeful", 2)
    b = renderer.conform_clip(cfg, a, tmp_path / "b.mp4", timeline.scenes[1].duration + tr)
    assert abs(float(video_validator.probe(renderer.conform_clip(cfg, short, tmp_path / "l.mp4", 2.0))["format"]["duration"]) - 2) < .1
    mix = audio_library.build_mix(cfg, timeline, sc, 3, tmp_path / "mix.wav")
    with wave.open(str(mix)) as f:
        assert (f.getnchannels(), f.getframerate()) == (2, 48000)
    ass = subtitle_generator.write_ass(cfg, timeline, tmp_path / "c.ass", "Part 1", None)
    out = renderer.render(cfg, [a, b], timeline, ass, mix, tmp_path / "out.mp4")
    facts = video_validator.validate(cfg, out, timeline, 2, 0)
    assert facts["width"] == 1080 and facts["mean_volume_db"] > -35
    with pytest.raises(ContentRejected, match="reuse"):
        video_validator.validate(cfg, out, timeline, 2, 2)
    mute = tmp_path / "mute.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(out), "-an", "-c", "copy", str(mute)], check=True)
    with pytest.raises(ContentRejected, match="no AAC sound"):
        video_validator.validate(cfg, mute, timeline, 2, 0)
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(out.read_bytes()[:5000])
    with pytest.raises(ContentRejected):
        video_validator.validate(cfg, broken, timeline, 2, 0)
    assert renderer.thumbnail(cfg, pic, "A title: with 'quotes'", tmp_path / "t.jpg").stat().st_size > 10000


@pytest.mark.parametrize("mood", ["tender", "hopeful", "sorrowful", "tense"])
def test_music_and_sfx(mood):
    rng = np.random.default_rng(0)
    m = audio_library.music(mood, 6, rng, 50, 3.2)
    assert m.shape == (6 * 48000, 2) and np.isfinite(m).all() and .08 < np.sqrt((m ** 2).mean()) < .12
    if mood == "tense":
        for n in ("wind", "rain", "thunder", "fire", "crowd", "water", "footsteps", "door", "birds", "heartbeat", "chime", "coins"):
            x = audio_library.sfx(n, 2, rng)
            assert np.isfinite(x).all() and np.abs(x).max() > .05, n


@needs_kokoro
def test_real_voice(tmp_path, monkeypatch):
    monkeypatch.setenv("MODEL_DIR", str(MODELS))
    tl = vg.build_timeline(Config({"voice.provider": "kokoro"}), None, scenes(), {"narrator": "narrator", "jesus": "jesus"}, tmp_path)
    assert tl.provider == "kokoro" and 3 < tl.duration < 9
