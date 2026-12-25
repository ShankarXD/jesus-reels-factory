"""Renders the sample story on your own computer: no keys, no database, characters painted by code. python scripts/demo.py"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
import demo_art  # noqa: E402

from src.config import Config, setup_logging  # noqa: E402
from src.http import Http  # noqa: E402
from src.quality import video_validator  # noqa: E402
from src.storage import LocalStorage  # noqa: E402
from src.video import audio_library, renderer, scene_generator, subtitle_generator, voice_generator  # noqa: E402
from src.video.models_download import ensure  # noqa: E402


class NoRepo:
    def __init__(self, art): self.art = art
    def scenes(self, eid): return self.art
    def save_scene(self, *a, **k): pass


def main():
    setup_logging()
    cfg = Config({"voice.provider": "kokoro"})
    ensure(cfg)
    s = json.loads((ROOT / "tests/fixtures/sample_episode.json").read_text())
    work = ROOT / ".work/demo"
    (work / "store").mkdir(parents=True, exist_ok=True)
    source = [(x["same_picture_as"] or i + 1) - 1 for i, x in enumerate(s["scenes"])]
    art_rigs = {i: demo_art.shot(i, work / "store" / f"a{i}.jpg") for i in sorted(set(source))}
    rigs = [art_rigs[i] for i in source]
    scene_generator.face_rig.find = lambda *a: rigs
    cast = {c["key"]: c for c in [*s["new_characters"], {"key": "jesus", **cfg.style["jesus"]}]}
    voices = {"maya": "woman:1", "omar": "man:3", "jonas": "old_man:0", "jesus": "jesus", "narrator": "narrator"}
    tl = voice_generator.build_timeline(cfg, Http(), s["scenes"], voices, work)
    art = {i: {"image_path": f"a{i}.jpg", "image_provider": "code"} for i in range(len(rigs))}
    gen = scene_generator.SceneGenerator(cfg, NoRepo(art), LocalStorage(work / "store"), None)
    clips, pics, reused = gen.make("0a1b2c3d", s["scenes"], cast, {}, {}, tl, work)
    look = cfg.looks["captions"][0]
    ass = subtitle_generator.write_ass(cfg, tl, work / "c.ass", None, None, s["cover_text"], look)
    mix = audio_library.build_mix(cfg, tl, s["scenes"], 7, work / "mix.wav")
    out = ROOT / "out/demo.mp4"
    out.parent.mkdir(exist_ok=True)
    renderer.render(cfg, clips, tl, ass, mix, out)
    renderer.thumbnail(cfg, pics[0], s["cover_text"], out.with_suffix(".jpg"), look)
    print(out, video_validator.validate(cfg, out, tl, len(s["scenes"]), reused))


if __name__ == "__main__":
    main()
