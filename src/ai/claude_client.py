"""Claude through the official Anthropic SDK (paid, optional). Install with: pip install anthropic"""
import time

from ..errors import AuthError, PermanentError, QuotaError, TransientError
from .llm import LLM, flat_schema, parse_json

PRICES = {"claude-opus-5-6": (4, 20), "claude-sonnet-5-6": (2, 10), "claude-haiku-5-5": (0.10, 0.50)}  # $ per million tokens


class ClaudeLLM(LLM):
    name = "claude"

    def __init__(self, http, key, writer, reviewer, client=None):
        import anthropic
        self.sdk, self.http = anthropic, http
        self.models = {"writer": writer, "reviewer": reviewer}
        self.client = client or anthropic.Anthropic(api_key=key, max_retries=4, timeout=300)

    def _call(self, schema, system, prompt, role):
        a, model, t = self.sdk, self.models.get(role, self.models["writer"]), time.time()
        try:
            m = self.client.messages.create(
                model=model, max_tokens=16000, system=system, messages=[{"role": "user", "content": prompt}],
                output_config={"format": {"type": "json_schema", "schema": flat_schema(schema)}})
        except (a.AuthenticationError, a.PermissionDeniedError) as e:
            raise AuthError("Claude rejected the API key") from e
        except a.RateLimitError as e:
            raise QuotaError("Claude rate limit reached") from e
        except (a.APIConnectionError, a.InternalServerError) as e:
            raise TransientError(f"Claude unavailable: {type(e).__name__}") from e
        except a.BadRequestError as e:
            raise (QuotaError if "credit" in str(e).lower() else PermanentError)(f"Claude: {str(e)[:300]}") from e
        i, o = PRICES.get(model, (4, 20))
        self.http.record("claude", f"{role}:{model}", 200, True, int((time.time() - t) * 1000),
                         (m.usage.input_tokens * i + m.usage.output_tokens * o) / 1e6)
        if m.stop_reason == "refusal":
            raise PermanentError("Claude declined this story idea")
        if m.stop_reason != "end_turn":
            raise TransientError(f"Claude stopped early: {m.stop_reason}")
        return parse_json("".join(b.text for b in m.content if b.type == "text"), schema)
