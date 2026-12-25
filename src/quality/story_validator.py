"""Checks a script can fail without asking another AI. Returns plain-language problems the writer can fix."""
import re

from .duplicate_detector import too_similar

SCRIPTURE_CLAIM = re.compile(r"\b(the bible (says|tells|teaches)|scripture says|it is written|true story|really happened|"
                             r"(matthew|mark|luke|john|psalms?|proverbs|genesis|romans|isaiah)\s+\d+(:\d+)?)\b", re.I)
BAIT = re.compile(r"\b(type amen|comment amen|share (this )?(if|to)|like if|god will bless you if|don'?t scroll|scroll past|send money|donate)\b", re.I)


MAX_SCENE_WORDS = 16
CLICHE = re.compile(r"\b(healing journey|your feelings are valid|you are (never alone|enough)|everything happens for a reason|safe space|"
                    r"trust the process|god has a plan|believe in yourself|follow your heart|the moral (is|of))\b", re.I)


def _dialogue(scenes: list[dict], cfg, scripture_ref) -> list[str]:
    """Rules of the two-people-talking format."""
    bad, silent, off, words, his = [], 0, 0, 0, 0
    for i, sc in enumerate(scenes, 1):
        who, n = {ln["speaker"] for ln in sc["lines"]}, sum(len(ln["text"].split()) for ln in sc["lines"])
        words, his = words + n, his + (n if "jesus" in who else 0)
        if "narrator" in who:
            bad.append(f"Scene {i} uses a narrator. Only the people in the story may speak.")
        if len(who) > 1:
            bad.append(f"Scene {i} has {len(who)} speakers; each scene is one shot with one speaker. Split it.")
        if n > MAX_SCENE_WORDS:
            bad.append(f"Scene {i} has {n} spoken words; the limit is {MAX_SCENE_WORDS}. Shorten or split it.")
        if not sc["lines"]:
            silent += 1
            if not 1.2 <= sc["silence_after"] <= 3.0:
                bad.append(f"Scene {i} is silent, so its silence_after must be 1.2-3.0 seconds.")
        off += bool(who - set(sc["characters"]) - {"narrator"})
    if scenes and not scenes[0]["lines"]:
        bad.append("Scene 1 must begin with the person's first line, not with silence.")
    elif scenes and scenes[0]["lines"][0]["speaker"] == "jesus":
        bad.append("The first line belongs to the person in trouble, not to Jesus.")
    if silent > cfg["story.max_silent_scenes"]:
        bad.append(f"{silent} silent scenes; at most {cfg['story.max_silent_scenes']} are allowed.")
    if len({ln["speaker"] for sc in scenes for ln in sc["lines"]}) > 4:
        bad.append("More than 4 people speak. Use two or three, four at most.")
    if off > 2 and not scripture_ref:
        bad.append("The speaker is off screen in more than 2 scenes. Show whoever is talking.")
    if not scripture_ref and words and his / words > cfg["story.max_jesus_share"]:
        bad.append(f"Jesus speaks {his / words:.0%} of the words; keep him under {cfg['story.max_jesus_share']:.0%}. He listens more than he talks.")
    fresh = 0
    for i, sc in enumerate(scenes, 1):
        j = sc["same_picture_as"]
        fresh += j == 0
        if j and (not 1 <= j < i or scenes[j - 1]["same_picture_as"]):
            bad.append(f"Scene {i}: same_picture_as must be 0 or the number of an earlier scene that has its own picture.")
        elif j and (set(sc["characters"]) != set(scenes[j - 1]["characters"]) or sc["location"] != scenes[j - 1]["location"]):
            bad.append(f"Scene {i} repeats the picture of scene {j} but shows other people or another place.")
    if fresh > cfg["story.max_pictures"]:
        bad.append(f"{fresh} different pictures; the limit is {cfg['story.max_pictures']}. Cut back to earlier framings with same_picture_as.")
    shots = [sc["shot"] for sc in scenes]
    if scenes and (shots[0] != "wide" or shots[-1] != "wide"):
        bad.append("The first and the last scene must be wide shots.")
    if shots.count("close") < 2 or shots.count("wide") > len(shots) // 2:
        bad.append("Use more close shots: at least 2 close, and no more than half wide.")
    return bad


def check(s: dict, cfg, *, known_characters=frozenset(), locations=frozenset(), scripture_ref=None, recent_captions=()) -> list[str]:
    bad, scenes, talk = [], s["scenes"], cfg["story.format"] == "dialogue"
    lo, hi = cfg["story.scenes"]
    if not lo <= len(scenes) <= hi:
        bad.append(f"There are {len(scenes)} scenes; use {lo}-{hi}.")
    lines = [ln for sc in scenes for ln in sc["lines"]]
    words = sum(len(ln["text"].split()) for ln in lines)
    if not cfg["story.min_words"] <= words <= cfg["story.max_words"]:
        bad.append(f"The spoken text is {words} words; it must be {cfg['story.min_words']}-{cfg['story.max_words']}.")
    people = set(known_characters) | {c["key"] for c in s["new_characters"]} | {"jesus"}
    places = set(locations) | {x["key"] for x in s["new_locations"]}
    for i, sc in enumerate(scenes, 1):
        if not sc["lines"] and not talk:
            bad.append(f"Scene {i} has no spoken line.")
        if unknown := {ln["speaker"] for ln in sc["lines"]} - people - {"narrator"}:
            bad.append(f"Scene {i} uses speakers that are not defined: {', '.join(sorted(unknown))}.")
        if unknown := set(sc["characters"]) - people:
            bad.append(f"Scene {i} shows characters that are not defined: {', '.join(sorted(unknown))}.")
        if sc["location"] not in places:
            bad.append(f"Scene {i} uses the undefined location '{sc['location']}'.")
        if len(sc["characters"]) > 3:
            bad.append(f"Scene {i} shows more than 3 characters.")
        if len(sc["visual"].split()) < 20:
            bad.append(f"Scene {i}'s visual is too short to draw without context.")
    if talk:
        bad += _dialogue(scenes, cfg, scripture_ref)
    if not any("jesus" in sc["characters"] for sc in scenes):
        bad.append("Jesus is never visible. He must help, teach or guide someone.")
    if not any(ln["speaker"] == "jesus" for ln in lines):
        bad.append("Jesus never speaks. Give him at least one short line.")
    spoken = " ".join(ln["text"] for ln in lines) + " " + " ".join(s[k] for k in ("caption", "lesson", "cover_text", "question"))
    if not scripture_ref and (m := SCRIPTURE_CLAIM.search(spoken)):
        bad.append(f"A fictional story must not claim scripture or truth ('{m.group(0)}'). Remove it.")
    if m := CLICHE.search(" ".join(ln["text"] for ln in lines)):
        bad.append(f"Replace the greeting-card phrase '{m.group(0)}' with something this person would really say.")
    if m := BAIT.search(spoken):
        bad.append(f"Remove the engagement bait ('{m.group(0)}').")
    if not 1 <= len(s["cover_text"].split()) <= 7:
        bad.append("cover_text must be 2-6 words.")
    if not s["question"].strip().endswith("?") or len(s["question"].split()) > 18:
        bad.append("question must be one short, honest question ending with '?'.")
    if not s["caption"].strip():
        bad.append("The caption is empty.")
    elif too_similar(s["caption"], recent_captions, 0.6):
        bad.append("The caption is almost the same as a recent one. Write a different one.")
    return bad
