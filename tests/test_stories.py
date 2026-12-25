import copy
import json
import random
from pathlib import Path

import httpx
import pytest

from src.ai import caption_generator, continuity_engine, hook_generator
from src.ai.llm import GeminiLLM, flat_schema
from src.ai.schemas import EpisodeScript, Review, SeriesPlan
from src.ai.story_engine import StoryEngine
from src.config import Config, redact
from src.errors import ContentRejected, QuotaError
from src.http import Http
from src.quality import story_validator
from src.quality.duplicate_detector import tokens
from src.scheduler.rotation_engine import choose_idea, choose_look, decide
from src.video.scene_generator import compose_prompt

SAMPLE = json.loads((Path(__file__).parent / "fixtures/sample_episode.json").read_text())
CFG = Config()
CHAPTERS = {"Matthew": 28, "Mark": 16, "Luke": 24, "John": 21}


# ---- rotation ---------------------------------------------------------------
def simulate(days, per_day=6, max_active=2):
    out, series, pos = [], [], 0
    for _ in range(days):
        for s in series:
            s["parts_today"] = 0
        for _ in range(per_day):
            active = [s for s in series if s["last_number"] < s["planned_parts"]]
            d = decide(pos, CFG["rotation.pattern"], active, max_active=max_active, max_parts_per_day=2)
            if d.action == "new_series":
                series.append({"id": chr(65 + len(series)), "planned_parts": 4, "last_number": 1, "last_status": "rendered", "parts_today": 1})
                out.append(f"{series[-1]['id']}1")
            elif d.action == "continue":
                s = next(x for x in series if x["id"] == d.story_id)
                s["last_number"] += 1
                s["parts_today"] += 1
                out.append(f"{s['id']}{s['last_number']}")
            else:
                out.append("S")
            assert sum(s["last_number"] < s["planned_parts"] for s in series) <= max_active
            pos += 1
    return out


def test_first_day_matches_the_requested_rotation():
    assert simulate(1) == ["S", "A1", "S", "A2", "S", "B1"]


def test_series_are_finished_in_order_and_before_too_many_start():
    seq = simulate(20)
    for sid in {x[0] for x in seq if x != "S"}:
        parts = [int(x[1:]) for x in seq if x[0] == sid]
        assert parts == list(range(1, len(parts) + 1))
    assert seq.count("S") == len(seq) // 2


def test_a_failed_part_blocks_only_its_own_series():
    broken = {"id": "A", "planned_parts": 4, "last_number": 2, "last_status": "failed", "parts_today": 0}
    good = {"id": "B", "planned_parts": 4, "last_number": 1, "last_status": "rendered", "parts_today": 0}
    kw = dict(max_active=2, max_parts_per_day=2)
    assert decide(1, ["standalone", "series"], [broken, good], **kw).story_id == "B"
    assert decide(1, ["standalone", "series"], [broken, {**good, "last_status": "failed"}], **kw).action == "standalone"


def test_a_whole_year_without_repeating_an_idea():
    """1,095 standalone stories and 274 series from the real bank: every idea once, looks always changing."""
    rng, recent, used = random.Random(3), [], set()
    for i in range(1095 + 274):
        kind = "series" if i % 5 == 4 else "standalone"
        idea = choose_idea(kind, CFG.matrix, CFG.bank, used, recent, i - i // 5, CFG["rotation.standalone_categories"], rng)
        look = choose_look(CFG.looks, recent, rng)
        assert idea.get("seed_id") and idea["seed_id"] not in used, f"ideas ran out after {i} stories"
        if recent:
            assert look["style"] != recent[0]["look"]["style"] and look["jesus"] != recent[0]["look"]["jesus"]
        used.add(idea["seed_id"])
        recent = [{**{k: idea.get(k) for k in ("theme", "setting", "protagonist", "twist", "scripture_ref", "category")}, "kind": kind, "look": look, "plan": {}}] + recent[:249]


def test_the_bank_is_clean():
    ids, problems = [], []
    for name, rows in CFG.bank.items():
        for r in rows:
            ids.append(r["id"])
            if name == "passages":
                book, _, v = r["ref"].partition(" ")
                assert book in CHAPTERS and 1 <= int(v.split(":")[0]) <= CHAPTERS[book], r["ref"]
                continue
            assert all(str(r[k]).strip() for k in ("who", "where", "problem", "jesus_as", "turn", "theme", "tone")), r["id"]
            assert not name.startswith("series") or len(r["cliffhangers"]) == r["parts"] - 1 and 3 <= r["parts"] <= 5, r["id"]
            problems.append((r["id"], r["problem"] + " " + r["turn"]))
    assert len(ids) == len(set(ids))
    sets = [(i, tokens(p)) for i, p in problems]
    twins = [(a, b) for n, (a, x) in enumerate(sets) for b, y in sets[n + 1:] if len(x & y) / len(x | y) > .4]
    assert not twins, twins[:10]


# ---- script rules --------------------------------------------------------------
def problems(**changes):
    s = copy.deepcopy(SAMPLE)
    for k, v in changes.items():
        s[k] = v
    return " ".join(story_validator.check(s, CFG))


def test_sample_script_passes():
    assert problems() == ""


def test_rules_catch_bad_scripts():
    no_jesus = [{**sc, "characters": [], "lines": [x for x in sc["lines"] if x["speaker"] != "jesus"] or [{"speaker": "maya", "text": "And", "emotion": ""}]} for sc in SAMPLE["scenes"]]
    assert "Jesus is never visible" in problems(scenes=no_jesus) and "Jesus never speaks" in problems(scenes=no_jesus)
    assert "must not claim scripture" in problems(caption="This is a true story from Luke 15:11.")
    assert "bait" in problems(caption="Type amen if you agree.")
    assert "3 scenes" in problems(scenes=SAMPLE["scenes"][:3])
    assert "not defined" in problems(new_characters=[])


def scene(i, **kw):
    return [{**sc, **kw} if n == i else sc for n, sc in enumerate(SAMPLE["scenes"])]


def line(who, text="Same words here."):
    return {"speaker": who, "text": text, "emotion": ""}


def test_dialogue_format_rules():
    assert "uses a narrator" in problems(scenes=scene(2, lines=[line("narrator")]))
    assert "2 speakers" in problems(scenes=scene(2, lines=[line("maya"), line("jesus")]))
    assert "begin with the person's first line" in problems(scenes=scene(0, lines=[], silence_after=2))
    assert "belongs to the person" in problems(scenes=scene(0, lines=[line("jesus")]))
    assert "4 silent scenes" in problems(scenes=scene(2, lines=[], silence_after=2))
    assert "earlier scene" in problems(scenes=scene(3, same_picture_as=9)) and "other people" in problems(scenes=scene(3, same_picture_as=3))
    assert "1.2-3.0 seconds" in problems(scenes=scene(6, silence_after=0.1))
    assert "wide shots" in problems(scenes=scene(0, shot="close"))
    talk = [{**sc, "lines": [line("jesus", "He talks and talks and talks here for a very, very long time tonight.")] * 1} if "jesus" in sc["characters"] and i else sc for i, sc in enumerate(SAMPLE["scenes"])]
    assert "Jesus speaks" in problems(scenes=talk)
    assert "greeting-card" in problems(scenes=scene(3, lines=[line("jesus", "Everything happens for a reason.")]))
    assert "the limit is" in problems(scenes=scene(5, lines=[line("maya", "word " * 25)]))


def test_narrated_format_still_works():
    cfg = Config({"story.format": "narrated"})
    s = copy.deepcopy(SAMPLE)
    for sc in s["scenes"]:
        sc["lines"] = sc["lines"] or [line("narrator")]
    assert story_validator.check(s, cfg) == []
    good = StoryEngine(FakeLLM(s, GOOD), cfg).write(kind="standalone", idea={"category": "emotional", "protagonist": "a", "setting": "b", "theme": "c", "twist": "d"})
    assert good["scenes"][0]["lines"][0]["speaker"] == "narrator"


def test_hooks():
    best = hook_generator.best
    assert best(["Hi, do you mind if I sit here?", "I sold his boat this morning."]) == "I sold his boat this morning."
    assert best(["I feel so lost.", "Hello, can you help me?", "Sometimes life is hard."]) is None
    assert best(["I sold his boat this morning."], ["I sold his boat this morning"]) is None
    assert best(["Once upon a time there was a boy.", "The merchant laughed until the beggar said his son's name."], fmt="narrated").startswith("The merchant")


def test_captions_state_part_source_and_never_mislabel_fiction():
    c = dict(kind="series", series_title="The Poor Boy", number=2, total=4, is_final=False, text="Someone lied. #x", lesson="L", question="Would you?", hashtags=["#a b", "#Jesus"], scripture_ref=None)
    out = caption_generator.build(**c)
    assert "The Poor Boy | PART 2" in out and "Part 3" in out and "fictional story" in out and "#ab" in out and out.count("#Jesus") == 1
    assert "FINAL PART" in caption_generator.build(**{**c, "number": 4, "is_final": True})
    assert "retelling of Luke 15:11-32" in caption_generator.build(**{**c, "kind": "standalone", "scripture_ref": "Luke 15:11-32"})


def test_prompt_carries_exact_looks_and_place():
    cast = {c["key"]: c for c in SAMPLE["new_characters"]} | {"jesus": {"key": "jesus", **CFG.style["jesus"]}}
    loc = {x["key"]: x["description"] for x in SAMPLE["new_locations"]}
    p = compose_prompt(SAMPLE["scenes"][0], cast, loc, CFG.style, ["jesus", "maya"])
    assert "teal surgical cap" in p and "deep terracotta wool shawl" in p and "red emergency lamps" in p and "Reference image 1 shows Maya" in p
    assert " maya " not in p


# ---- continuity ------------------------------------------------------------------
def plan():
    return {"title": "T", "premise": "P", "moral": "M", "characters": SAMPLE["new_characters"], "locations": SAMPLE["new_locations"],
            "parts": [{"title": str(i), "outline": "o", "ending": "e"} for i in range(3)]}


def test_bible_remembers_and_first_description_wins():
    b = continuity_engine.new_bible(plan())
    s = copy.deepcopy(SAMPLE)
    s["bible"]["open_questions"], s["new_locations"][0]["description"] = ["Who took Mira?"], "CHANGED"
    b = continuity_engine.merge(b, 1, s)
    assert b["locations"]["corridor"] != "CHANGED" and b["open_questions"] == ["Who took Mira?"]
    s["bible"].update(open_questions=[], resolved_questions=["Who took Mira?"])
    b = continuity_engine.merge(b, 2, s)
    text = continuity_engine.brief(b, SAMPLE["new_characters"], 3)
    assert b["open_questions"] == [] and SAMPLE["summary"] in text and "worn blue hospital bracelet" in text


# ---- language model -----------------------------------------------------------------
class FakeLLM:
    def __init__(self, *answers):
        self.answers, self.prompts = list(answers), []

    def structured(self, schema, system, prompt, role="writer"):
        self.prompts.append(prompt)
        return schema.model_validate(self.answers.pop(0))


GOOD = {"story_score": 9, "continuity_score": 9, "faith_score": 9, "dialogue_score": 9, "clarity_score": 9, "twist_score": 9, "issues": []}


def test_writer_repairs_a_rejected_draft_then_gives_up():
    bad, idea = {**SAMPLE, "caption": ""}, {"category": "emotional", "protagonist": "a", "setting": "b", "theme": "c", "twist": "d"}
    llm = FakeLLM(bad, SAMPLE, GOOD)
    assert StoryEngine(llm, CFG).write(kind="standalone", idea=idea)["hook"]
    assert "caption is empty" in llm.prompts[1] and "Beats: scene 1 is hook" in llm.prompts[0]
    with pytest.raises(ContentRejected):
        StoryEngine(FakeLLM(bad, bad, bad, bad), CFG).write(kind="standalone", idea=idea)


def gemini(handler, models=("m1", "m2")):
    return GeminiLLM(Http(transport=httpx.MockTransport(handler), sleep=lambda s: None), "k" * 20, list(models))


def answer(d):
    return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "```json\n" + json.dumps(d) + "\n```"}]}}]})


def test_gemini_moves_to_the_next_model_when_quota_ends():
    seen = []

    def h(r):
        seen.append(r.url.path)
        return httpx.Response(429, text="quota") if "m1" in r.url.path else answer(GOOD)
    assert gemini(h).structured(Review, "s", "p").story_score == 9 and "m2" in seen[-1]
    with pytest.raises(QuotaError):
        gemini(lambda r: httpx.Response(429, text="quota")).structured(Review, "s", "p")


def test_gemini_falls_back_to_older_field_names_and_fixes_bad_json():
    calls = []

    def h(r):
        cfg = json.loads(r.content)["generationConfig"]
        calls.append(cfg)
        if "responseFormat" in cfg:
            return httpx.Response(400, text='Unknown name "responseFormat"')
        return answer({"nope": 1}) if len(calls) == 2 else answer(GOOD)
    assert gemini(h).structured(Review, "s", "p").faith_score == 9 and "responseJsonSchema" in calls[-1]


def test_claude_adapter():
    anthropic = pytest.importorskip("anthropic")
    from src.ai.claude_client import ClaudeLLM
    logs = []

    class Msgs:
        def create(self, **kw):
            assert kw["output_config"]["format"]["schema"]["additionalProperties"] is False
            block = type("B", (), {"type": "text", "text": json.dumps(GOOD)})
            return type("M", (), {"stop_reason": "end_turn", "content": [block], "usage": type("U", (), {"input_tokens": 1000, "output_tokens": 1000})})
    c = ClaudeLLM(Http(sink=lambda *a: logs.append(a)), "k", "claude-sonnet-5-6", "claude-haiku-5-5", client=type("C", (), {"messages": Msgs()}))
    assert c.structured(Review, "s", "p").story_score == 9 and logs[0][5] == pytest.approx(0.012) and anthropic


def test_schemas_have_no_references_left():
    for m in (EpisodeScript, SeriesPlan, Review):
        assert "$ref" not in json.dumps(flat_schema(m)) and "$defs" not in json.dumps(flat_schema(m))


def test_secrets_never_reach_logs(monkeypatch):
    monkeypatch.setenv("META_PAGE_ACCESS_TOKEN", "EAAB-secret-token")
    t = redact("https://x/?access_token=abcdefghijklmnop EAAB-secret-token postgresql://u:pw@h/db https://api.telegram.org/bot123456:ABCDEFGHIJK/send")
    assert "secret" not in t and "abcdefghij" not in t and ":pw@" not in t and "ABCDEFGHIJK" not in t


def test_small_slips_are_repaired_instead_of_rejected():
    s = copy.deepcopy(SAMPLE)
    s["scenes"][3]["same_picture_as"] = 14                       # a later scene
    s["scenes"][5].update(same_picture_as=1)                     # other people
    s["scenes"][8]["same_picture_as"] = 4                        # a scene that is itself a repeat
    s["scenes"][7].update(same_picture_as=0, visual="maya cries")
    s["scenes"][6]["silence_after"] = 9
    story_validator.repair(s, CFG)
    assert story_validator.check(s, CFG) == [] and s["scenes"][3]["same_picture_as"] == 2 and s["scenes"][7]["same_picture_as"] == 7
    many = copy.deepcopy(SAMPLE)
    for sc in many["scenes"]:
        sc["same_picture_as"] = 0
    story_validator.repair(many, CFG)
    assert sum(not sc["same_picture_as"] for sc in many["scenes"]) <= CFG["story.max_pictures"] and story_validator.check(many, CFG) == []


# ---- story arc ----------------------------------------------------------------
def test_the_sample_follows_the_arc():
    at, total = story_validator.arc_times(SAMPLE["scenes"])
    assert list(at) == list(story_validator.BEATS) and story_validator._arc(SAMPLE["scenes"]) == []
    assert at["conflict"] <= 4 and at["build"] <= 14 and 40 <= total <= 56


def test_a_script_without_a_real_arc_goes_back():
    s = copy.deepcopy(SAMPLE["scenes"])
    for sc in s[1:]:
        sc["beat"] = "build"
    assert "no conflict and no payoff" in story_validator._arc(s)[0]
    s = copy.deepcopy(SAMPLE["scenes"])
    s[0]["lines"][0]["text"] = "word " * 18
    s[-3]["lines"][0]["text"] = "word " * 20
    text = " ".join(story_validator._arc(s))
    assert "two seconds" in text and "ONE sentence" in text


def test_only_the_hook_may_be_narrated():
    s = copy.deepcopy(SAMPLE)
    s["scenes"][0]["lines"][0].update(speaker="narrator", text="Everyone in the village hated this man. But Jesus did something nobody expected.")
    assert not any("narrator" in p for p in story_validator.check(s, CFG))
    s["scenes"][4]["lines"][0]["speaker"] = "narrator"
    assert any("narrator" in p for p in story_validator.check(s, CFG))
