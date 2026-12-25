"""Word-by-word captions as an ASS file, placed clear of Facebook's buttons and description area."""
import re
from pathlib import Path

CAPTION_Y, LABEL_Y, MAX_WORDS, MAX_CHARS = 1190, 300, 4, 20


def _split(phrase) -> list[list]:
    """Even groups, so no single word is left alone at the end of a phrase."""
    for k in range(1, len(phrase) + 1):
        cut = [round(i * len(phrase) / k) for i in range(k + 1)]
        parts = [phrase[p:q] for p, q in zip(cut, cut[1:])]
        if all(len(p) == 1 or (len(p) <= MAX_WORDS and len(" ".join(w.text for w in p)) <= MAX_CHARS) for p in parts):
            return parts
    return [phrase]


HOOK_Y = 250


def hook_size(t: str) -> int:
    return 118 if len(t) <= 22 else 100 if len(t) <= 34 else 84


def chunks(words) -> list[list]:
    out, cur = [], []
    for w in words:
        if cur and (w.line != cur[-1].line or re.search(r"[.?!,;:]['\"\u201d\u2019]?$", cur[-1].text)):
            out += _split(cur)
            cur = []
        cur.append(w)
    return out + (_split(cur) if cur else [])


def ts(t: float) -> str:
    c = max(0, round(t * 100))
    return f"{c // 360000}:{c // 6000 % 60:02}:{c // 100 % 60:02}.{c % 100:02}"


def clean(t: str) -> str:
    return t.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def header(font="Poppins") -> str:
    b, k = (-1, 1) if font == "Poppins" else (0, {"Archivo Black": .86, "Titan One": .9}.get(font, 1.06))
    return ("[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 0\nScaledBorderAndShadow: yes\n\n[V4+ Styles]\n"
            "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,"
            "Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding\n"
            f"Style: Cap,{font},{round(108 * k)},&H00FFFFFF,&H00FFFFFF,&H00140C06,&H78000000,{b},0,0,0,100,100,0,0,1,6,3,5,80,80,0,1\n"
            "Style: Label,Poppins,48,&H00FFFFFF,&H00FFFFFF,&H60140C06,&H90000000,-1,0,0,0,100,100,5,0,1,2,2,5,100,100,0,1\n"
            f"Style: Title,{font},{round(128 * k)},&H00FFFFFF,&H00FFFFFF,&H00140C06,&H78000000,{b},0,0,0,100,100,0,0,1,5,4,2,90,90,430,1\n\n"
            "[Events]\nFormat: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n")


def write_ass(cfg, timeline, out: Path, opening_label: str | None, ending_label: str | None,
              cover_text: str = "", style: dict | None = None) -> Path:
    style = style or cfg.caption_style(None)
    c = style["accent"]
    on, groups, ev = f"{{\\c&H{c[4:6]}{c[2:4]}{c[0:2]}&}}", chunks(timeline.words), []
    for gi, g in enumerate(groups):
        nxt = groups[gi + 1][0].start if gi + 1 < len(groups) else timeline.duration
        for i, w in enumerate(g):
            end = g[i + 1].start if i + 1 < len(g) else min(w.end + .28, nxt)
            body = " ".join(on + clean(x.text) + "{\\c&HFFFFFF&}" if x is w else clean(x.text) for x in g)
            pop = "\\fscx88\\fscy88\\t(0,90,\\fscx100\\fscy100)" if i == 0 else ""
            if end > w.start:
                ev.append(f"Dialogue: 1,{ts(w.start)},{ts(end)},Cap,,0,0,0,,{{\\an5\\pos(540,{CAPTION_Y}){pop}}}{body}")
    d = timeline.duration
    for text, a, b in ((opening_label, .15, 2.9), (ending_label, d - 2.0, d)):
        if text:
            ev.append(f"Dialogue: 2,{ts(a)},{ts(b)},Label,,0,0,0,,{{\\an5\\pos(540,{LABEL_Y})\\fad(250,300)}}{clean(text).upper()}")
    if cover_text:                                     # says what is at stake before the sound is even on
        ev.append(f"Dialogue: 3,{ts(0)},{ts(min(2.3, d))},Title,,0,0,0,,{{\\an8\\pos(540,{HOOK_Y})\\fs{hook_size(cover_text)}\\fad(0,220)}}{on}{clean(cover_text)}")
    out.write_text(header(style["font"]) + "\n".join(ev) + "\n", encoding="utf-8")
    return out
