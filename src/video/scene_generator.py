"""Turns script scenes into pictures and moving clips. Every prompt is complete by itself."""
import logging
import re
import wave
from pathlib import Path

from ..errors import AuthError, ContentRejected, FactoryError, PermanentError, QuotaError, TransientError
from . import depth_motion, face_rig, puppet, renderer
from .video_provider import small_jpeg

log = logging.getLogger("scenes")
CAMERA = {"push_in": "slow push in", "pull_out": "slow pull back", "orbit_left": "slow arc to the left", "orbit_right": "slow arc to the right",
          "crane_up": "slow rise", "crane_down": "slow descent", "drift": "gentle handheld drift"}


def clean(t: str) -> str:
    return re.sub(r"\s+", " ", t).strip()


def compose_prompt(scene: dict, cast: dict[str, dict], locations: dict[str, str], style: dict, with_refs: list[str] = ()) -> str:
    """Looks come word for word from the database, never from the writer, so nobody changes between scenes."""
    visible = [cast[k] for k in scene["characters"] if k in cast]
    text = scene["visual"]
    for c in visible:
        text = re.sub(rf"\b{re.escape(c['key'])}\b", c["name"], text)
    who = " ".join(f"{c['name']} is {clean(c['visual_dna'])}." if c["key"] != "jesus" else f"{clean(c['visual_dna'])}." for c in visible)
    refs = " ".join(f"Reference image {i} shows {cast[k]['name']}: keep exactly the same face, skin color, hair, build and clothing colors." for i, k in enumerate(with_refs))
    toon = cartoon(style)
    return clean(f"{style['style']}. {toon} SCENE: {text} CHARACTERS: {who or 'No people in the frame.'} {refs} "
                 f"PLACE: {locations.get(scene['location'], '')} Time: {scene['time_of_day']}. Mood: {scene['mood']}. "
                 f"{style['composition']} {style['avoid']} The whole picture, people and set, is made in one consistent look: {style['style']}.")


def cartoon(style: dict) -> str:
    """Without this the picture model slips into photographs as soon as a place or an older face is described in detail."""
    return (f"Every person is {style.get('medium', 'a stylized 3D cartoon character')}: oversized head, large expressive cartoon eyes, exaggerated simple features, "
            "clearly an animated cartoon and never a real human. Skin keeps its natural warm color in every light and every emotion, never white, gray or chalky. "
            "Every sign, shopfront, screen, label, book and sheet of paper is blank or shows only simple shapes and color.")


def portrait_prompt(c: dict, style: dict) -> str:
    return clean(f"{style['style']}. {cartoon(style)} Character design portrait of one cartoon person, three-quarter view from the knees up, facing the camera, neutral relaxed pose, "
                 f"lips gently closed, plain soft warm-gray background, even light. {c['visual_dna']} {style['avoid']}")


def motion_prompt(scene: dict) -> str:
    return clean(f"{scene['motion']} Camera: {CAMERA[scene['camera']]}. Natural, subtle body movement, blinking, breathing, cloth and hair moving in the air. "
                 "Faces and clothing stay identical. No cuts, no text, no talking to the camera.")


def talk_prompt(scene: dict, name: str) -> str:
    return clean(f"{name} speaks with restrained, natural emotion. {scene['motion']} Expressive hands, blinking, breathing, small shifts of weight. "
                 "Everyone else listens with a closed mouth. The painted style, faces and clothing stay identical. Steady camera.")


def voice_slice(src: Path, start: float, seconds: float, out: Path) -> Path:
    with wave.open(str(src)) as f:
        sr = f.getframerate()
        f.setpos(min(f.getnframes(), int(start * sr)))
        data = f.readframes(int(seconds * sr))
    with wave.open(str(out), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(sr)
        f.writeframes(data.ljust(int(max(seconds, 2.1) * sr) * 2, b"\0"))
    return out


class SceneGenerator:
    def __init__(self, cfg, repo, storage, images, fallback=None, motion=None, llm=None):
        self.cfg, self.repo, self.storage = cfg, repo, storage
        self.images, self.fallback, self.motion, self.llm = images, fallback, motion, llm

    def ensure_references(self, characters: list[dict], work: Path, style: dict | None = None) -> dict[str, bytes]:
        """One stored portrait per character, made once and reused in every scene of every episode."""
        out = {}
        for c in characters:
            p = work / f"ref_{c['key']}.jpg"
            if c["reference_path"]:
                self.storage.download(c["reference_path"], p)
            else:
                self._picture(portrait_prompt(c, style or self.cfg.style), [], p, "")
                self.repo.set_reference(c["id"], self.storage.upload(p, f"characters/{c['id']}.jpg"))
            out[c["key"]] = small_jpeg(p)
        return out

    def _picture(self, prompt, refs, out, simple):
        """Same provider twice, then a plainer prompt, then the second provider."""
        plan = [(self.images, prompt)] * 2 + ([(self.images, simple)] if simple else []) + ([(self.fallback, prompt)] if self.fallback else [])
        last: Exception = TransientError("no picture provider")
        for provider, text in plan:
            try:
                provider.generate(text, refs, out)
                return provider.name
            except AuthError:
                raise
            except QuotaError as e:
                if not self.fallback or provider is self.fallback:
                    raise
                last = e
            except (TransientError, PermanentError) as e:
                log.warning("picture failed on %s: %s", provider.name, str(e)[:160])
                last = e
        raise last

    def make(self, eid: str, scenes: list[dict], cast: dict, locations: dict, refs: dict, timeline, work: Path, style: dict | None = None) -> tuple[list[Path], list[Path], int]:
        done, pictures, clips, reused = self.repo.scenes(eid), [], [], 0
        style = style or self.cfg.style
        hero = {i for i, s in enumerate(scenes) if s["key_scene"]}
        hero = set(sorted(hero | {0})[: self.cfg["motion.hybrid_scenes"]]) if self.cfg["motion.mode"] == "hybrid" else set(range(len(scenes)))
        for i, s in enumerate(scenes):               # all pictures first: a quota stop then costs no render time
            img, old = work / f"s{i:02d}.jpg", done.get(i)
            if src := s.get("same_picture_as"):          # reverse shot: same picture, no cost
                pictures.append(pictures[src - 1])
                continue
            if old and old["image_path"]:
                pictures.append(self.storage.download(old["image_path"], img))
                continue
            keys = [k for k in s["characters"] if k in refs]
            prompt = compose_prompt(s, cast, locations, style, keys)
            names = " and ".join(cast[k]["name"] for k in s["characters"] if k in cast)
            plain = f"{names}, a quiet emotional moment" if names else "A wide peaceful landscape"
            simple = compose_prompt({**s, "visual": plain}, cast, locations, style, keys)
            try:
                name, status, err = self._picture(prompt, [refs[k] for k in keys], img, simple), "image_ready", None
            except (AuthError, QuotaError):
                raise
            except FactoryError as e:                # last resort: the neighbouring picture with a different camera move
                if not pictures or reused >= 1:
                    self.repo.save_scene(eid, i, prompt=prompt, status="failed", error=str(e)[:400])
                    raise ContentRejected(f"scene {i + 1} could not be drawn: {str(e)[:200]}") from e
                img.write_bytes(pictures[-1].read_bytes())
                name, status, err, reused = "reused", "fallback", str(e)[:400], reused + 1
            path = self.storage.upload(img, f"episodes/{eid}/s{i:02d}.jpg")
            self.repo.save_scene(eid, i, prompt=prompt, image_path=path, image_provider=name, status=status, error=err)
            pictures.append(img)
        reused = max(reused, sum(1 for r in done.values() if r["image_provider"] == "reused"))
        tail, fps = self.cfg["render.transition"], self.cfg["render.fps"]
        rigs = face_rig.find(self.cfg, self.llm, pictures, scenes, cast)
        for i, s in enumerate(scenes):
            need, out, how = timeline.scenes[i].duration + (tail if i < len(scenes) - 1 else 0), work / f"c{i:02d}.mp4", "depth"
            begin, speaker = timeline.scenes[i].start, next((ln["speaker"] for ln in s["lines"] if ln["speaker"] in s["characters"]), None)
            if self.motion and i in hero:
                try:
                    if speaker:
                        raw = self.motion.talk(pictures[i], voice_slice(timeline.voice_wav, begin, need, work / f"say{i:02d}.wav"), need,
                                               talk_prompt(s, cast[speaker]["name"]), work / f"raw{i:02d}.mp4")
                    else:
                        raw = self.motion.animate(pictures[i], motion_prompt(s), need, work / f"raw{i:02d}.mp4")
                    renderer.conform_clip(self.cfg, raw, out, need)
                    how = "ai_video"
                except AuthError:
                    raise
                except FactoryError as e:            # out of budget or failed: the free camera takes over
                    log.warning("AI video skipped for scene %d: %s", i + 1, str(e)[:160])
            if how == "depth":
                acts = [(r, *puppet.mouth_track(timeline, begin, need, r["key"], fps)) for r in rigs[i]]
                again = sum(x.get("same_picture_as") == s["same_picture_as"] for x in scenes[:i]) + 1 if s.get("same_picture_as") else 0
                how = "talking" if any(r["key"] == speaker for r in rigs[i]) else "depth"
                depth_motion.render_clip(self.cfg, pictures[i], out, need, s["camera"], s["mood"], puppets=acts, tighter=min(3, again) * .09, seed=i * 7919 + int(eid.replace("-", "")[:6], 16) if isinstance(eid, str) else i)
            self.repo.save_scene(eid, i, prompt=compose_prompt(s, cast, locations, style), status="done", motion_provider=how)
            clips.append(out)
        return clips, pictures, reused
