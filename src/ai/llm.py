"""Language model providers behind one method: structured(schema, system, prompt, role) -> validated object."""
import copy
import json
import logging
import re

from pydantic import BaseModel, ValidationError

from ..errors import AuthError, PermanentError, QuotaError, TransientError
from ..http import Http

log = logging.getLogger("llm")


def flat_schema(model: type[BaseModel]) -> dict:
    """JSON Schema with every $ref inlined, which all providers accept."""
    raw = model.model_json_schema()
    defs = raw.pop("$defs", {})

    def walk(n):
        if isinstance(n, dict):
            if "$ref" in n:
                return {**walk(copy.deepcopy(defs[n["$ref"].split("/")[-1]])), **{k: v for k, v in n.items() if k == "description"}}
            return {k: walk(v) for k, v in n.items() if k != "title" or not isinstance(v, str)}
        return [walk(x) for x in n] if isinstance(n, list) else n
    return walk(raw)


def parse_json(text: str, schema: type[BaseModel]):
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise TransientError("the model returned no JSON")
    return schema.model_validate(json.loads(m.group(0)))


class LLM:
    name = "base"

    def _call(self, schema, system, prompt, role) -> BaseModel:
        raise NotImplementedError

    def structured(self, schema: type[BaseModel], system: str, prompt: str, role="writer"):
        """Bad JSON gets two more chances, with the validation error shown to the model."""
        note = ""
        for attempt in range(3):
            try:
                return self._call(schema, system, prompt + note, role)
            except (ValidationError, json.JSONDecodeError) as e:
                log.warning("invalid structure from %s (try %d)", self.name, attempt + 1)
                note = f"\n\nYour previous answer was not valid: {str(e)[:600]}\nReturn the complete corrected JSON."
        raise TransientError(f"{self.name} kept returning invalid JSON")


class GeminiLLM(LLM):
    """Google AI Studio. The free tier has a separate daily quota per model, so the list is a quota ladder."""
    name = "gemini"
    BASE = "https://generativelanguage.googleapis.com/v1beta/models"

    def __init__(self, http: Http, key: str, models: list[str]):
        self.http, self.key, self.models = http, key, list(models)
        self.legacy = False                       # flips once if the API wants the older field names

    def vision(self, schema, prompt: str, jpegs_b64: list[str]):
        """Looks at pictures. Same quota ladder and validation as text."""
        self.images = jpegs_b64
        try:
            return self.structured(schema, "You locate facial features in illustrations with pixel-level care.", prompt, "vision")
        finally:
            self.images = []

    images: list = []

    def _body(self, schema, system, prompt):
        js = flat_schema(schema)
        fmt = ({"responseMimeType": "application/json", "responseJsonSchema": js} if self.legacy
               else {"responseFormat": {"text": {"mimeType": "application/json", "schema": js}}})
        return {"systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [*({"inlineData": {"mimeType": "image/jpeg", "data": d}} for d in self.images), {"text": prompt}]}], "generationConfig": fmt}

    def _call(self, schema, system, prompt, role):
        order = self.models if role == "writer" else self.models[::-1]        # save the strongest models for writing
        last: Exception | None = None
        for model in order:
            for _ in range(2):
                try:
                    r = self.http.request("gemini", f"{role}:{model}", "POST", f"{self.BASE}/{model}:generateContent",
                                          headers={"x-goog-api-key": self.key}, json=self._body(schema, system, prompt), retries=2, timeout=300)
                    return self._read(r.json(), schema)
                except PermanentError as e:
                    if not self.legacy and "HTTP 400" in str(e) and re.search(r"responseFormat|response_format|Unknown name", str(e)):
                        self.legacy = True
                        continue
                    if "HTTP 404" not in str(e) and "HTTP 400" not in str(e):
                        raise
                    last = e                      # model retired or refuses this request: try the next one
                except (QuotaError, TransientError) as e:
                    last = e
                break
            log.info("%s skipped (%s), trying the next model", model, " ".join(str(last).split())[:260])
        raise last if last else PermanentError("no Gemini model configured")

    @staticmethod
    def _read(d, schema):
        c = (d.get("candidates") or [None])[0]
        if not c:
            raise PermanentError(f"gemini HTTP 400: prompt blocked {d.get('promptFeedback', {})}")
        if c.get("finishReason") not in (None, "STOP"):
            raise TransientError(f"gemini stopped early: {c.get('finishReason')}")
        return parse_json("".join(p.get("text", "") for p in (c.get("content") or {}).get("parts") or [] if not p.get("thought")), schema)


def make_llm(cfg, http) -> LLM:
    if cfg["llm.provider"] == "claude":
        from .claude_client import ClaudeLLM
        return ClaudeLLM(http, cfg.env("ANTHROPIC_API_KEY", True), cfg["llm.claude_writer"], cfg["llm.claude_reviewer"])
    if cfg["llm.provider"] == "gemini":
        return GeminiLLM(http, cfg.env("GEMINI_API_KEY", True), cfg["llm.gemini_models"])
    raise AuthError(f"unknown llm.provider {cfg['llm.provider']}")
