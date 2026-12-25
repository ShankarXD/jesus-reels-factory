"""Final Facebook captions. Facts (part number, series name, source) are added by code, never by the model."""
import re

BASE_TAGS = ["#Jesus", "#ChristianReels"]


def tags(raw: list[str], limit=5) -> list[str]:
    out = []
    for t in BASE_TAGS + list(raw):
        t = "#" + re.sub(r"[^A-Za-z0-9]", "", t)
        if len(t) > 2 and t.lower() not in [x.lower() for x in out]:
            out.append(t)
    return out[:limit]


def source_note(scripture_ref: str | None) -> str:
    return f"A retelling of {scripture_ref}." if scripture_ref else "A fictional story inspired by the teachings of Jesus."


def build(*, kind, series_title, number, total, is_final, text, lesson, question, hashtags, scripture_ref) -> str:
    text = re.sub(r"#\w+", "", text).strip()
    parts = []
    if kind == "series":
        parts.append(f"{series_title} | " + ("FINAL PART" if is_final else f"PART {number}"))
        parts.append(text)
        parts.append(lesson if is_final else f"The story continues in Part {number + 1}. Follow so you don't miss it.")
    else:
        parts += [text, lesson]
    parts.append(question.strip())
    parts += [source_note(scripture_ref), " ".join(tags(hashtags))]
    return "\n\n".join(p for p in parts if p)
