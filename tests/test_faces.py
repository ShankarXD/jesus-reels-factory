"""Talking faces and acted voices: the mouth/eye puppet, face rigs, Gemini takes, voice casting and the paid avatar."""
import base64
import io
import json
import shutil
import sys
import wave
from pathlib import Path

import cv2
import httpx
import numpy as np
import pytest

from src.config import Config
from src.database.models import SceneTiming, Timeline, Word
from src.errors import AuthError, PermanentError, QuotaError, TransientError
from src.http import Http
from src.video import face_rig
from src.video import voice_generator as vg
from src.video.puppet import Puppet, mouth_track
from src.video.scene_generator import voice_slice
from src.video.video_provider import Fal

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is not installed")
SR = 48000


def http(handler):
    return Http(transport=httpx.MockTransport(handler), sleep=lambda s: None)


def tone(seconds, sr=SR, amp=.3):
    return (np.sin(2 * np.pi * 200 * np.arange(int(seconds * sr)) / sr) * amp).astype(np.float32)


def wav_bytes(audio, sr=SR):
    b = io.BytesIO()
    with wave.open(b, "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(sr)
        f.writeframes((np.asarray(audio) * 32767).astype("<i2").tobytes())
    return b.getvalue()


# ---- puppet -------------------------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def art(tmp_path_factory):
    """Painted pictures with exact rigs: 0 = two people, 4 = close-up of Ray, 7 = Sam."""
    pytest.importorskip("cairocffi")
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
    try:
        import demo_art
    finally:
        sys.path.pop(0)
    d, out = tmp_path_factory.mktemp("art"), {}
    for i in (0, 4, 15):
        rigs = demo_art.shot(i, d / f"{i}.jpg")
        out[i] = cv2.cvtColor(cv2.imread(str(d / f"{i}.jpg")), cv2.COLOR_BGR2RGB), rigs
    return out


def changed(a, b):
    return np.abs(a.astype(int) - b).max(2)


def eye_boxes(p):
    return [(slice(int(y - ry), int(y + ry) + 1), slice(int(x - rx), int(x + rx) + 1)) for x, y, rx, ry in p.eyes]


def open_time(p):
    """A moment far from any blink."""
    return next(t for t in np.arange(0, 60, .05) if min(abs(t - b) for b in p.blinks) > .6)


@pytest.mark.parametrize("i,face", [(0, 0), (0, 1), (4, 0), (15, 0)])
def test_jaw_moves_only_the_mouth_box(art, i, face):
    img, rigs = art[i]
    p, out = Puppet(img, rigs[face], 1), img.copy()
    p.draw(out, open_time(p), 1.0, .2)
    d, (x0, y0, x1, y1) = changed(out, img), p.box
    assert (d[y0:y1, x0:x1] > 25).mean() > .01
    d[y0:y1, x0:x1] = 0
    assert d.max() == 0
    assert all(changed(out, img)[e].max() == 0 for e in eye_boxes(p))


def test_open_mouth_leaves_no_seam_and_opens_wider_with_the_jaw(art):
    img, (rig, *_) = art[4]
    p, area = Puppet(img, rig, 1), []
    x0, y0, x1, y1 = p.box
    for jaw in (.3, .6, 1):
        out = img.copy()
        p.draw(out, open_time(p), jaw, .26)
        d = changed(out, img)[y0:y1, x0:x1]
        area.append((d > 40).sum())
        assert max(d[0].max(), d[-1].max(), d[:, 0].max(), d[:, -1].max()) <= 3
    assert area == sorted(area) and area[0] < area[-1]


def test_closed_mouth_and_open_eyes_change_nothing(art):
    for img, rigs in art.values():
        for rig in rigs:
            p, out = Puppet(img, rig, 3), img.copy()
            p.draw(out, open_time(p), 0.0, 0.0)
            assert np.array_equal(out, img)


def test_blink_closes_and_reopens(art):
    img, (rig, *_) = art[4]
    p = Puppet(img, rig, 5)
    b = next(b for b in p.blinks if all(abs(b - o) > 1 for o in p.blinks if o != b))

    def eyes(t):
        out = img.copy()
        p.draw(out, t)
        d = changed(out, img)
        inside = [(d[e] > 25).mean() for e in eye_boxes(p)]
        for x, y, rx, ry in p.eyes:
            d[int(y - ry * 1.2):int(y + ry * 1.2) + 1, int(x - rx) - 1:int(x + rx) + 2] = 0
        assert d.max() == 0                                             # a blink touches the eyes only
        return min(inside)
    assert eyes(b - .4) == 0 and eyes(b) > .5 and eyes(b + .4) == 0
    assert 0 < eyes(b + .06) < eyes(b)


def test_blink_survives_an_overlapping_mouth_box(art):
    """Two heads close together, or a tilted head: painting one mouth must not wipe out what was painted before it."""
    img, (rig, *_) = art[4]
    other = {**rig, "mouth": [rig["eyes"][0][0], rig["eyes"][0][1] + .03, rig["mouth"][2], 0]}
    a, b, out = Puppet(img, rig, 5), Puppet(img, other, 5), img.copy()
    a.draw(out, a.blinks[0])
    shut = out.copy()
    b._talk(out, .05, 0)                                                # opens by a few pixels
    e = eye_boxes(a)[0]
    assert changed(shut, img)[e].mean() > 20 and changed(out, shut)[e].mean() < changed(out, img)[e].mean() / 2


@pytest.mark.parametrize("deg", [-29, 0, 29])
@pytest.mark.parametrize("w", [.004, .013, .3, .59])
def test_faces_at_edges_and_tiny_faces_never_crash(w, deg):
    img = np.random.default_rng(0).integers(0, 255, (480, 270, 3), np.uint8)
    for x in (0, .02, .5, .98, 1):
        for y in (0, .02, .5, .98, 1):
            rig = {"key": "a", "mouth": [x, y, w, deg], "chin": min(1.05, y + w * .4), "face": [x, y - .05, max(w, .03), max(w, .02)],
                   "eyes": [[x - w / 3, y - w * .4, w / 5, w / 9], [x + w / 3, y - w * .4, w / 5, w / 9]]}
            p, out = Puppet(img, rig, 1), img.copy()
            for t, jaw, lips in ((p.blinks[0], 1, .26), (1.0, .5, -.1), (2.0, .01, 0)):
                p.draw(out, t, jaw, lips)
            assert out.shape == img.shape
            ax, ay = p.sway(*np.mgrid[0:270:9, 0:480:9].astype(np.float32), 1.0, 1.0)
            assert np.isfinite(ax).all() and np.isfinite(ay).all()


# ---- mouth track --------------------------------------------------------------------------------------------------------
def spoken(tmp_path, words, audio):
    (tmp_path / "v.wav").write_bytes(wav_bytes(audio))
    return Timeline([SceneTiming(0, len(audio) / SR)], words, tmp_path / "v.wav", len(audio) / SR)


def test_mouth_rests_in_silence_and_while_others_speak(tmp_path):
    audio = np.concatenate([tone(1), np.zeros(SR, np.float32), tone(1)])
    tl = spoken(tmp_path, [Word("away", 0, 1, 0, "ray"), Word("late", 1, 2, 0, "ray"), Word("father", 2, 3, 1, "sam")], audio)
    jaw, lips, loud = mouth_track(tl, 0, 3, "ray", 24)
    assert len(jaw) == len(lips) == len(loud) == 72
    assert jaw[4:20].max() > .5 and jaw[26:].max() == 0                  # silent word, then somebody else
    assert np.abs(lips[50:]).max() == 0 and loud[52:].max() == 0
    sam = mouth_track(tl, 0, 3, "sam", 24)[0]
    assert sam[:46].max() == 0 and sam[50:].max() > .5
    assert not any(t.any() for t in mouth_track(tl, 0, 3, "nobody", 24))


def test_lips_close_on_m_b_p_and_shape_vowels(tmp_path):
    words = [Word(w, i, i + 1, 0, "ray") for i, w in enumerate(("ama", "aba", "apa", "ooo", "eee"))]
    jaw, lips, _ = mouth_track(spoken(tmp_path, words, tone(5)), 0, 5, "ray", 30)
    for i in range(3):
        a = jaw[i * 30:(i + 1) * 30]
        assert a[13:17].min() < .1 and a[2:8].max() > .8 and a[22:28].max() > .8
    assert lips[105] > .2 and lips[135] < -.05                            # round for oo, wide for ee
    assert 0 <= jaw.min() and jaw.max() <= 1


def test_track_past_the_end_of_the_sound(tmp_path):
    tl = spoken(tmp_path, [Word("--", 0, 1, 0, "ray")], tone(1))
    for start, secs in ((.5, 2), (5, 1), (0, .5)):
        jaw, lips, loud = mouth_track(tl, start, secs, "ray", 24)
        assert len(jaw) == len(lips) == len(loud) == round(secs * 24) and np.isfinite(jaw).all()


# ---- rigs ---------------------------------------------------------------------------------------------------------------
def face(**kw):
    pt = lambda x, y: {"x": x, "y": y}  # noqa: E731
    d = {"character": "ray", "mouth_left": pt(400, 500), "mouth_right": pt(600, 500), "mouth_center": pt(500, 500), "chin": pt(500, 580),
         "left_eye_top_left": pt(380, 380), "left_eye_bottom_right": pt(450, 400), "right_eye_top_left": pt(550, 380), "right_eye_bottom_right": pt(620, 400),
         "head_top_left": pt(300, 250), "head_bottom_right": pt(700, 600), "confidence": 9}
    return face_rig.Face(**{**d, **{k: pt(*v) if isinstance(v, tuple) else v for k, v in kw.items()}})


def test_to_rig_measures_a_good_face():
    r = face_rig.to_rig(face())
    assert r["key"] == "ray" and r["mouth"] == pytest.approx([.5, .5, .2, 0]) and r["chin"] == .58
    assert r["face"] == pytest.approx([.5, .425, .2, .175]) and r["eyes"][0] == pytest.approx([.415, .39, .035, .01])
    assert face_rig.to_rig(face(mouth_right=(600, 520)))["mouth"][3] == pytest.approx(10.08, abs=.1)
    assert face_rig.to_rig(face(mouth_right=(600, 700)))["mouth"][3] == 0       # no head is tilted that far


@pytest.mark.parametrize("bad", [
    {"confidence": 4}, {"mouth_left": (600, 500), "mouth_right": (400, 500)}, {"mouth_right": (405, 500)}, {"mouth_left": (100, 500), "mouth_right": (900, 500)},
    {"chin": (500, 490)}, {"chin": (500, 800)}, {"mouth_center": (200, 500)}, {"left_eye_top_left": (380, 520), "left_eye_bottom_right": (450, 540)},
    {"right_eye_bottom_right": (550, 400)}, {"left_eye_top_left": (450, 400), "left_eye_bottom_right": (380, 380)},
    {"head_bottom_right": (310, 600)}, {"head_top_left": (700, 600), "head_bottom_right": (300, 250)}])
def test_to_rig_rejects_impossible_faces(bad):
    assert face_rig.to_rig(face(**bad)) is None


def lip_picture(line_y):
    g = np.full((1000, 600), 170, np.uint8)
    cv2.line(g, (200, line_y), (400, line_y), 40, 5)
    return g


def test_refine_snaps_within_its_limit_only():
    rig = lambda y: {"mouth": [.5, y / 1000, 1 / 3, 0]}  # noqa: E731    200 px wide mouth: the limit is 32 px
    for off in (-28, -12, 0, 9, 28):
        assert face_rig.refine(lip_picture(500 + off), rig(500))["mouth"][1] * 1000 == pytest.approx(500 + off, abs=1.5)
    for off in (-60, 45, 200):                                                  # e.g. a moustache edge or the collar
        assert abs(face_rig.refine(lip_picture(500 + off), rig(500))["mouth"][1] * 1000 - 500) <= 32
    assert face_rig.refine(np.full((1000, 600), 170, np.uint8), rig(500))["mouth"][1] == .5
    noise = np.random.default_rng(2).integers(0, 255, (1000, 600), np.uint8)
    for y in (0, 3, 500, 997, 1000):
        assert abs(face_rig.refine(noise, rig(y))["mouth"][1] * 1000 - y) <= 32.01


def test_refine_finds_the_painted_lips(art):
    img, (rig, *_) = art[4]
    gray, (x, y, w, _) = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY), rig["mouth"]
    for off in (-20, 14):
        got = face_rig.refine(gray, {"mouth": [x, y + off / 1920, w, 0]})["mouth"]
        assert abs(got[1] - y) * 1920 < 8 and got[0] == x


class Eyes:
    def __init__(self, result): self.result, self.seen = result, None

    def vision(self, schema, prompt, images):
        self.seen = prompt, images
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def test_find_keeps_expected_faces_and_survives_failure(tmp_path):
    for i in range(2):
        cv2.imwrite(str(tmp_path / f"{i}.jpg"), cv2.cvtColor(lip_picture(505), cv2.COLOR_GRAY2BGR))
    pics, cfg = [tmp_path / "0.jpg", tmp_path / "1.jpg"], Config()
    scenes, cast = [{"characters": ["ray"]}, {"characters": []}], {"ray": {"name": "Ray", "visual_dna": "old man, white hair"}}
    good = Eyes(face_rig.Rigs(pictures=[{"index": 0, "faces": [face().model_dump(), face(character="stranger").model_dump(), face(confidence=1).model_dump()]},
                                       {"index": 1, "faces": [face().model_dump()]}, {"index": 7, "faces": [face().model_dump()]}]))
    out = face_rig.find(cfg, good, pics, scenes, cast)
    assert [len(x) for x in out] == [1, 0] and .3 < out[0][0]["mouth"][1] < .7
    assert "in order: ray" in good.seen[0]                      # second look: only the wanted head, enlarged
    assert all(base64.b64decode(b).startswith(b"\xff\xd8") for b in good.seen[1])
    for e in (QuotaError("q"), TransientError("t"), PermanentError("p")):
        assert face_rig.find(cfg, Eyes(e), pics, scenes, cast) == [[], []]
    assert face_rig.find(cfg, object(), pics, scenes, cast) == [[], []]          # a provider without eyes
    off = Eyes(None)
    assert face_rig.find(Config({"motion.talking_faces": False}), off, pics, scenes, cast) == [[], []] and off.seen is None
    with pytest.raises(AuthError):
        face_rig.find(cfg, Eyes(AuthError("key")), pics, scenes, cast)


# ---- takes and casting --------------------------------------------------------------------------------------------------
TEXTS = ["I waited, every Tuesday, by the dryer.", "Why?", "Because she always came on Tuesdays.", "And now?", "Now I just fold."]


def secs(text): return .07 * (len(text) + 8)


def recording(texts, pauses, sr=16000, breath=True):
    """Lines as tones of increasing loudness, with a short breath inside long lines."""
    parts = [np.zeros(int(.2 * sr), np.float32)]
    for i, t in enumerate(texts):
        n, amp = secs(t), .2 + .05 * i
        parts += [tone(n * .4, sr, amp), np.zeros(int(.13 * sr), np.float32), tone(n * .6, sr, amp)] if breath and len(t) > 20 else [tone(n, sr, amp)]
        parts.append(np.zeros(int((pauses[i] if i < len(pauses) else .3) * sr), np.float32))
    return np.concatenate(parts), sr


@pytest.mark.parametrize("n,pauses", [(2, [.5]), (3, [.9, .3]), (5, [.35, 1.4, .5, .7]), (5, [.8, .8, .3, .3])])
def test_split_takes_finds_every_line(n, pauses):
    audio, sr = recording(TEXTS[:n], pauses)
    parts = vg.split_takes(audio, sr, TEXTS[:n])
    assert len(parts) == n
    for i, (p, t) in enumerate(zip(parts, TEXTS, strict=False)):
        assert np.abs(p).max() == pytest.approx(.2 + .05 * i, abs=.01)            # the right line, not its neighbour
        assert len(p) / sr == pytest.approx(secs(t) + (.13 if len(t) > 20 else 0) + .09, abs=.08)


def test_split_takes_refuses_recordings_that_do_not_match():
    audio, sr = recording(TEXTS[:2], [.5], breath=False)
    assert vg.split_takes(audio, sr, TEXTS[:1])[0] is audio
    with pytest.raises(TransientError):
        vg.split_takes(audio, sr, TEXTS[:4])                                     # lines missing
    with pytest.raises(TransientError):
        vg.split_takes(tone(4, sr), sr, TEXTS[:2])                               # no pause at all
    with pytest.raises(TransientError, match="match"):
        vg.split_takes(np.concatenate([tone(.3, sr), np.zeros(sr, np.float32), tone(6, sr)]), sr, [TEXTS[0], "Why?"])
    with np.errstate(all="ignore"), pytest.raises(TransientError):
        vg.split_takes(np.zeros(3 * sr, np.float32), sr, TEXTS[:2])


@pytest.mark.parametrize("provider", ["gemini", "kokoro"])
def test_two_people_never_share_a_voice(provider):
    table = Config()[f"voice.{provider}"]
    for slot in ("man", "woman", "old_man", "old_woman"):
        for n in range(8):
            v = {"a": f"{slot}:{n}", "b": f"{slot}:{n}", "jesus": "jesus", "narrator": "narrator", "kid": f"boy:{n}"}
            got = vg.cast_voices(table, v, ["a", "b", "a", "kid", "jesus", "narrator"])        # fixed voices are asked for last
            assert len(set(got.values())) == 5, got
            assert got["jesus"] == table["jesus"] and got["narrator"] == table["narrator"]


def test_casting_choices():
    table = {"narrator": "N", "man": ["A", "B", "C"], "boy": ["C"]}
    assert vg.cast_voices(table, {"x": "man:4"}, ["x"]) == {"x": "B"}                          # wraps around
    assert vg.cast_voices(table, {"x": "man:1", "y": "man:1"}, ["x", "y"]) == {"x": "B", "y": "C"}
    assert vg.cast_voices(table, {"x": "man:2", "y": "boy"}, ["x", "y"]) == {"x": "A", "y": "C"}
    assert vg.cast_voices(table, {"x": "boy", "y": "boy"}, ["x", "y"]) == {"x": "C", "y": "C"}  # only one voice exists
    assert vg.cast_voices(table, {}, ["x"]) == {"x": "N"}


# ---- Gemini -------------------------------------------------------------------------------------------------------------
class FakeKokoro:
    name = "kokoro"
    said: list = []

    def __init__(self, cfg, http): pass

    def speak(self, text, voice, slot, emotion):
        FakeKokoro.said.append(text)
        return tone(.3 * len(text.split()), 24000), 24000, None


@pytest.fixture
def gemini_cfg(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setitem(vg.PROVIDERS, "kokoro", FakeKokoro)
    monkeypatch.setattr(vg, "KokoroVoice", FakeKokoro)
    monkeypatch.setattr(FakeKokoro, "said", [])
    return Config({"voice.provider": "gemini", "voice.gemini_models": ["m1", "m2"], "story.duration": [4, 30]})


def reply(audio: bytes):
    return httpx.Response(200, json={"steps": [{"type": "thought"}, {"content": [{"type": "text", "text": "x"}, {"type": "audio", "data": base64.b64encode(audio).decode()}]}]})


def acted(r):
    """A stand-in for the voice model: speaks exactly what the request asks for."""
    a, sr = recording([t["text"].removesuffix(" <short pause>") for t in json.loads(r.content)["input"][0]["content"]], [.5] * 9)
    return reply(wav_bytes(a, sr))


LINES = [{"speaker": s, "text": t, "emotion": e} for s, t, e in zip(("ray", "sam", "ray", "jesus", "ray"), TEXTS, ("tired", "", "sad", "calm", "soft"), strict=True)]
VOICES = {"ray": "old_man:0", "sam": "boy:0", "jesus": "jesus"}


def scenes():
    return [{"lines": LINES[:2]}, {"lines": LINES[2:]}]


@needs_ffmpeg
def test_gemini_request_and_whole_conversation(gemini_cfg, tmp_path):
    seen = []

    def h(r):
        seen.append((str(r.url), r.headers["x-goog-api-key"], json.loads(r.content)))
        return acted(r)
    tl = vg.build_timeline(gemini_cfg, http(h), scenes(), VOICES, tmp_path)
    assert tl.provider == "gemini" and not FakeKokoro.said
    assert [w.text for w in tl.words] == " ".join(TEXTS).split() and [w.speaker for w in tl.words if w.line == 3] == ["jesus"] * 2
    assert len(seen) == 2                                                       # three people: one pair, then the third alone
    url, key, body = seen[0]
    assert url == vg.GeminiVoice.URL and key == "test-key" and "test-key" not in url
    assert set(body) == {"model", "input", "generation_config"} and body["model"] == "m1"
    assert body["generation_config"] == {"speech_config": {"speakers": [{"speaker": "ray", "voice": "Algenib"}, {"speaker": "sam", "voice": "Puck"}]}}
    (turn,), ray = body["input"], body["input"][0]["content"][0]
    assert turn["type"] == "user_input" and [t["annotations"][0]["speaker"] for t in turn["content"]] == ["ray", "sam", "ray", "ray"]
    assert ray["type"] == "text" and ray["text"].startswith(TEXTS[0]) and ray["annotations"][0]["type"] == "speech_metadata" and "tired" in ray["annotations"][0]["style"]
    assert "natural" in turn["content"][1]["annotations"][0]["style"]
    assert [s["speaker"] for s in seen[1][2]["generation_config"]["speech_config"]["speakers"]] == ["jesus"]


@needs_ffmpeg
def test_gemini_tries_the_next_model(gemini_cfg):
    models = []

    def h(r):
        models.append(json.loads(r.content)["model"])
        return httpx.Response(429, text="quota") if models[-1] == "m1" else acted(r)
    out = vg.GeminiVoice(gemini_cfg, http(h)).perform(LINES[:3], {"ray": "Algenib", "sam": "Puck"})
    assert models == ["m1", "m2"] and len(out) == 3 and all(sr == SR and len(a) > SR * .15 for a, sr in out)


@needs_ffmpeg
@pytest.mark.parametrize("why", ["quota", "retired", "empty", "garbage", "silence", "mismatch", "second request"])
def test_kokoro_takes_over_the_whole_reel(gemini_cfg, tmp_path, why):
    def h(r):
        single = len(json.loads(r.content)["input"][0]["content"]) == 1
        if why == "second request":
            return httpx.Response(429, text="quota") if single else acted(r)
        if why == "silence":                                                    # only the third person's own take is silent
            return reply(wav_bytes(np.zeros(SR))) if single else acted(r)
        return {"quota": httpx.Response(429, text="quota"), "retired": httpx.Response(404, text="no such model"), "empty": httpx.Response(200, json={"steps": []}),
                "garbage": reply(b"not audio"), "mismatch": reply(wav_bytes(tone(2)))}[why]
    tl = vg.build_timeline(gemini_cfg, http(h), scenes(), VOICES, tmp_path)
    assert tl.provider == "kokoro" and FakeKokoro.said == TEXTS                  # every line, not only the missing ones


def test_a_wrong_gemini_key_is_reported(gemini_cfg, tmp_path):
    with pytest.raises(AuthError):
        vg.build_timeline(gemini_cfg, http(lambda r: httpx.Response(403, text="bad key")), scenes(), VOICES, tmp_path)


# ---- paid avatar --------------------------------------------------------------------------------------------------------
class Used:
    def __init__(self, cost=0.0): self.cost = cost

    def used_today(self, service): return {"units": 0, "cost": self.cost}


def test_voice_slice(tmp_path):
    src = tmp_path / "v.wav"
    src.write_bytes(wav_bytes(np.concatenate([np.zeros(SR), tone(3)])))

    def cut(start, seconds):
        with wave.open(str(voice_slice(src, start, seconds, tmp_path / "s.wav"))) as f:
            assert (f.getframerate(), f.getnchannels(), f.getsampwidth()) == (SR, 1, 2)
            return np.frombuffer(f.readframes(f.getnframes()), "<i2")
    a = cut(.5, 3)
    assert len(a) == 3 * SR and not a[:SR // 2 - 10].any() and np.abs(a[SR // 2:]).max() > 9000
    b = cut(1.5, 1)                                                             # short lines are padded to the provider's minimum
    assert len(b) == int(2.1 * SR) and b[:SR].any() and not b[SR:].any()
    assert len(cut(3.5, 3)) == 3 * SR and not cut(9, 1).any()


def test_fal_talk_sends_picture_and_voice_within_budget(tmp_path):
    img, wav, calls = tmp_path / "i.png", tmp_path / "say.wav", []
    cv2.imwrite(str(img), np.random.default_rng(1).integers(0, 255, (1280, 720, 3), np.uint8))
    wav.write_bytes(wav_bytes(tone(2.2)))
    cfg = Config({"motion.daily_budget_usd": 1})

    def h(r):
        calls.append(r)
        if r.method == "POST":
            return httpx.Response(200, json={"status_url": "https://q.test/status", "response_url": "https://q.test/result"})
        return {"/status": httpx.Response(200, json={"status": "COMPLETED"}), "/result": httpx.Response(200, json={"video": {"url": "https://q.test/v.mp4"}}),
                "/v.mp4": httpx.Response(200, content=b"MP4")}[r.url.path]
    spent = []
    door = Http(sink=lambda *a: spent.append(a[5]), transport=httpx.MockTransport(h), sleep=lambda s: None)
    out = Fal(door, "k", cfg, Used(.8), sleep=lambda s: None).talk(img, wav, 2.2, "Ray speaks", tmp_path / "o.mp4")
    body = json.loads(calls[0].content)
    assert out.read_bytes() == b"MP4" and str(calls[0].url) == "https://queue.fal.run/" + cfg["motion.fal_avatar_model"] and calls[0].headers["authorization"] == "Key k"
    assert set(body) == {"image_url", "audio_url", "prompt"} and body["prompt"] == "Ray speaks"
    assert base64.b64decode(body["image_url"].removeprefix("data:image/jpeg;base64,")).startswith(b"\xff\xd8")
    assert base64.b64decode(body["audio_url"].removeprefix("data:audio/wav;base64,")) == wav.read_bytes()
    assert sum(spent) == pytest.approx(3 * cfg["motion.fal_avatar_cost_per_second"])
    calls.clear()
    with pytest.raises(QuotaError):
        Fal(door, "k", cfg, Used(.84)).talk(img, wav, 2.2, "p", tmp_path / "p.mp4")
    assert not calls and not (tmp_path / "p.mp4").exists()
