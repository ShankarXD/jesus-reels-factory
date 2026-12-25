"""The story bible: what the writer is told before each part, and what is remembered after it."""
import json


def new_bible(plan: dict) -> dict:
    return {"title": plan["title"], "premise": plan["premise"], "moral": plan["moral"],
            "locations": {x["key"]: x["description"] for x in plan["locations"]}, "parts": plan["parts"],
            "events": [], "current_conflict": "", "important_objects": [], "open_questions": [],
            "resolved_questions": [], "future_hints": [], "summaries": {}}


def merge(bible: dict, number: int, script: dict) -> dict:
    b, u = json.loads(json.dumps(bible)), script["bible"]
    b["events"] += [f"Part {number}: {e}" for e in u["events"]]
    for k in ("important_objects", "resolved_questions"):
        b[k] = list(dict.fromkeys(b[k] + u[k]))
    b["open_questions"] = [q for q in dict.fromkeys(b["open_questions"] + u["open_questions"]) if q not in u["resolved_questions"]]
    b["current_conflict"], b["future_hints"] = u["current_conflict"], u["future_hints"]
    b["locations"] = {**{x["key"]: x["description"] for x in script["new_locations"]}, **b["locations"]}  # first description always wins
    b["summaries"][str(number)] = script["summary"]
    return b


def brief(bible: dict, characters: list[dict], number: int) -> str:
    """Everything the writer needs for one part, and nothing that would let it redesign a character."""
    who = "\n".join(f"- {c['key']} = {c['name']} ({c['role']}). Looks: {c['visual_dna']} Personality: {c['personality']} "
                    f"Relationships: {c['relationships']}" for c in characters)
    last = bible["summaries"].get(str(number - 1), "This is the first part.")
    keep = {k: bible[k] for k in ("events", "current_conflict", "important_objects", "open_questions", "resolved_questions", "future_hints")}
    return (f"SERIES: {bible['title']}\nPREMISE: {bible['premise']}\nMORAL: {bible['moral']}\n\nFIXED CHARACTERS (never change looks or personality):\n{who}\n\n"
            f"LOCATIONS: {json.dumps(bible['locations'], ensure_ascii=False)}\n\nWHAT HAS HAPPENED: {json.dumps(keep, ensure_ascii=False)}\n\n"
            f"PREVIOUS PART: {last}\n\nALL PART OUTLINES: {json.dumps(bible['parts'], ensure_ascii=False)}")
