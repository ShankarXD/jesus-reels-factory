"""Optional weekly trend notes. Inspiration only: they steer mood and topics, never supply a plot."""
from ..errors import FactoryError


def trend_notes(cfg, http) -> str:
    if cfg["research.provider"] != "gemini_search":
        return ""
    q = ("Search for what kinds of short faith-based and moral storytelling videos people respond to this month. "
         "Answer with 5 short bullet points about themes, emotions and openings. No titles, no scripts, no creator names.")
    for model in cfg["llm.gemini_models"]:
        try:
            r = http.request("gemini", "research", "POST", f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                             headers={"x-goog-api-key": cfg.env("GEMINI_API_KEY", True)}, retries=1,
                             json={"contents": [{"parts": [{"text": q}]}], "tools": [{"google_search": {}}]})
            return "".join(p.get("text", "") for p in r.json()["candidates"][0]["content"]["parts"])[:1500]
        except (FactoryError, KeyError, IndexError):
            continue
    return ""
