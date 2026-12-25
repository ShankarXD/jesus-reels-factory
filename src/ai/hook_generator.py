"""Scores the opening lines the writer offers and keeps the strongest one."""
import re

GENERIC = re.compile(r"^(once upon|long ago|in a (small|quiet|distant)|there (was|once)|this is (the|a) story|have you ever|"
                     r"today|hello|hi\b|hey\b|welcome|did you know|in this|imagine|meet |excuse me|sometimes|life is|can i (sit|ask)|do you mind)", re.I)
VAGUE = re.compile(r"\b(i('m| am| feel)( just| so| really| completely)* (lost|broken|overwhelmed|sad|empty|alone|struggling|hopeless)|"
                   r"my journey|i need (help|hope|guidance)|why does god|everything (is|happens)|nothing makes sense|i can'?t go on)\b", re.I)
TENSION = re.compile(r"\b(refus\w*|laugh\w*|last|never|nobody|no one|lied|stole|steal\w*|hid|hiding|begg\w*|threw|lost|alone|secret|didn't|won't|can't|couldn't|"
                     r"wrong|regret\w*|betray\w*|bur(y|ied)|empty|broke\w*|ran|scream\w*|whisper\w*|only|before|until|but|debt|sold|locked|still|"
                     r"missed|forgot|closed|gone|fired|failed|again|waiting|gave|left|washed)\b", re.I)
STAKES = re.compile(r"\b(kill\w*|die[ds]?|dying|dead|surgeon|crash\w*|fire|burn\w*|drown\w*|missing|prison|arrest\w*|court|heart|minutes?|tonight|goodbye|funeral|"
                    r"blood|bomb|flood|trapped|bur(y|ied)|surviv\w*|sav(e|ed|ing)|murder\w*|guilty|custody|coma|ambulance)\b", re.I)
CONCRETE = re.compile(r"\b(\d+|two|three|four|five|six|seven|eight|nine|ten|twelve|twenty|thirty|forty|fifty|hundred|years?|days?|hours?|minutes?|"
                      r"mother|mom|mum|father|dad|son|daughter|brother|sister|wife|husband|boy|girl|child|baby|merchant|widow|stranger|thief|servant|"
                      r"phone|key|coat|shoes?|car|door|chair|plate|ring|letter|bread|coin|bus|house)\b", re.I)


def score(hook: str, fmt="dialogue") -> float:
    n, h = len(hook.split()), hook.strip()
    ideal = 8 if fmt == "dialogue" else 10
    s = 5.0 - abs(n - ideal) * 0.25 - (3 if n > 16 or n < 3 else 0)
    s -= 6 if GENERIC.search(h) else 0
    s += min(3, 1.2 * len(TENSION.findall(h))) + min(1.6, 0.8 * len(CONCRETE.findall(h)))
    s -= 1.5 * h.count("!")
    if fmt == "dialogue":
        s -= 6 if VAGUE.search(h) else 0
        s += min(4, 2 * len(STAKES.findall(h)))        # the danger has to be in the very first line
        s += 0.8 if re.search(r"\b(i|my|me|we|he|she|they)\b", h, re.I) else -0.5
    return s


def best(hooks: list[str], recent: list[str] = (), fmt="dialogue") -> str | None:
    used = {h.lower().strip(" .") for h in recent}
    ok = [h.strip() for h in hooks if h.strip() and h.lower().strip(" .") not in used and score(h, fmt) > 1.5]
    return max(ok, key=lambda h: score(h, fmt)) if ok else None
