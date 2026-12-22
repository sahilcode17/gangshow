"""LLM access with JSON validation, retries and per-call cost logging."""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Callable, Protocol, TypeVar

from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from ..config import settings
from ..models import LLMCall

T = TypeVar("T", bound=BaseModel)
MAX_RETRIES = 2  # so at most 3 attempts in total


@dataclass
class LLMResult:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = ""
    stop_reason: str = "end_turn"


class LLMError(RuntimeError):
    pass


class LLMValidationFailed(RuntimeError):
    def __init__(self, step: str, detail: str):
        super().__init__(f"{step}: output still invalid after {MAX_RETRIES + 1} attempts: {detail}")
        self.step = step
        self.detail = detail


class Backend(Protocol):
    def complete(self, step: str, system: str, user: str) -> LLMResult: ...


class AnthropicBackend:
    def __init__(self) -> None:
        import anthropic

        self._anthropic = anthropic
        self.client = anthropic.Anthropic()

    def complete(self, step: str, system: str, user: str) -> LLMResult:
        kwargs = dict(
            model=settings.llm_model,
            max_tokens=settings.llm_max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_config={"effort": settings.llm_effort},
        )
        if settings.llm_fallbacks:
            # On a safety-classifier refusal the API retries on a fallback model in the same call.
            resp = self.client.beta.messages.create(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs
            )
        else:
            resp = self.client.messages.create(**kwargs)
        usage = resp.usage
        text = "".join(getattr(b, "text", "") for b in resp.content if b.type == "text")
        return LLMResult(
            text, usage.input_tokens or 0, usage.output_tokens or 0, resp.model, resp.stop_reason or "end_turn"
        )


def strict_json_schema(model: type[BaseModel]) -> dict:
    """Pydantic JSON schema -> the strict form OpenAI-style APIs accept: $refs inlined,
    every property required, no extra properties, no titles/defaults."""
    raw = model.model_json_schema()
    defs = raw.pop("$defs", {})

    def walk(node):
        if isinstance(node, list):
            return [walk(x) for x in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            return walk(defs[node["$ref"].split("/")[-1]])
        out = {k: walk(v) for k, v in node.items() if k not in ("title", "default", "properties")}
        if "properties" in node:  # field names are data here, not keywords: keep them all
            out["properties"] = {name: walk(sub) for name, sub in node["properties"].items()}
        if out.get("type") == "object" and "properties" in out:
            out["required"] = list(out["properties"])
            out["additionalProperties"] = False
        return out

    return walk(raw)


class GroqBackend:
    """Groq's OpenAI-compatible chat completions API in JSON mode.

    The free tier is rate-limited per minute and per day; on HTTP 429 we wait for the
    retry-after the API gives (up to RATE_LIMIT_WAIT_S) and try again."""

    RATE_LIMIT_WAIT_S = 90
    RATE_LIMIT_TRIES = 4
    wants_schema = True
    retry_context_chars = 1500  # the free tier's per-minute token cap is small

    def __init__(self, http=None) -> None:
        import httpx

        if not settings.groq_api_key:
            raise LLMError("GROQ_API_KEY is not set")
        self.http = http or httpx.Client(timeout=180)
        self.schema_unsupported = False  # set if the model rejects strict schemas

    def complete(self, step: str, system: str, user: str, schema: type[BaseModel] | None = None) -> LLMResult:
        body = {
            "model": settings.llm_model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "max_tokens": settings.groq_max_tokens,
            "temperature": 0.8,
        }
        if settings.llm_model.startswith("openai/gpt-oss"):
            body["reasoning_effort"] = settings.groq_reasoning_effort
        if schema is not None and not self.schema_unsupported:
            # Strict structured output: enums, list lengths and required fields are enforced while generating.
            body["response_format"] = {"type": "json_schema", "json_schema": {
                "name": step, "schema": strict_json_schema(schema), "strict": True}}
            r = self._post(body)
            if r.status_code != 400 or self._error_code(r) == "json_validate_failed":
                return self._result(r)
            self.schema_unsupported = True  # e.g. model without structured outputs: use plain JSON mode
        body["response_format"] = {"type": "json_object"}
        return self._result(self._post(body))

    @staticmethod
    def _error_code(r) -> str:
        try:
            return str(r.json().get("error", {}).get("code") or "")
        except ValueError:
            return ""

    def _post(self, body: dict):
        headers = {"Authorization": f"Bearer {settings.groq_api_key}"}
        for i in range(self.RATE_LIMIT_TRIES):
            r = self.http.post(f"{settings.groq_base_url}/chat/completions", json=body, headers=headers)
            if r.status_code != 429 or i == self.RATE_LIMIT_TRIES - 1:
                break
            try:
                wait = float(r.headers.get("retry-after", "20"))
            except ValueError:
                wait = 20.0
            time.sleep(min(max(wait, 1.0), self.RATE_LIMIT_WAIT_S))
        return r

    def _result(self, r) -> LLMResult:
        if r.status_code >= 400:
            try:
                err = r.json().get("error", {})
                msg = err.get("message") or r.text
                if err.get("failed_generation"):  # JSON mode rejected the output; show it for the retry
                    msg += "\nOutput was: " + str(err["failed_generation"])[:3000]
            except ValueError:
                msg = r.text
            raise LLMError(f"Groq HTTP {r.status_code}: {msg[:4000]}")
        data = r.json()
        choice = data["choices"][0]
        usage = data.get("usage") or {}
        stop = {"length": "max_tokens"}.get(choice.get("finish_reason"), "end_turn")
        return LLMResult(
            choice["message"].get("content") or "",
            int(usage.get("prompt_tokens") or 0),
            int(usage.get("completion_tokens") or 0),
            data.get("model") or settings.llm_model,
            stop,
        )


_backend: Backend | None = None


def get_backend() -> Backend:
    global _backend
    if _backend is None:
        if settings.llm_mode == "fake":
            from .fake import FakeBackend

            _backend = FakeBackend()
        elif settings.llm_mode == "groq":
            _backend = GroqBackend()
        else:
            _backend = AnthropicBackend()
    return _backend


def set_backend(b: Backend | None) -> None:
    global _backend
    _backend = b


def cost_usd(input_tokens: int, output_tokens: int) -> float:
    return round(
        input_tokens * settings.llm_cost_input_per_mtok / 1e6
        + output_tokens * settings.llm_cost_output_per_mtok / 1e6,
        6,
    )


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def extract_json(text: str) -> dict:
    t = _FENCE.sub("", text.strip())
    start, end = t.find("{"), t.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no JSON object found in the reply")
    try:
        return json.loads(t[start : end + 1])
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON: {exc}") from exc


def call_structured(
    db: Session,
    step: str,
    system: str,
    user: str,
    schema: type[T],
    *,
    group_id: int | None = None,
    episode_id: int | None = None,
    check: Callable[[T], None] | None = None,
    backend: Backend | None = None,
) -> T:
    """Call the LLM, parse JSON, validate with `schema` (+ optional semantic `check`).

    On invalid output, retry up to MAX_RETRIES times, telling the model what was wrong.
    Every attempt is logged in llm_calls with tokens and cost."""
    be = backend or get_backend()
    prompt = user
    last_err = "unknown error"
    for attempt in range(1, MAX_RETRIES + 2):
        t0 = time.monotonic()
        rec = LLMCall(
            group_id=group_id, episode_id=episode_id, step=step, model=settings.llm_model,
            attempt=attempt, prompt_text=(system + "\n\n=== USER ===\n" + prompt)[:60000],
        )
        db.add(rec)
        text = ""
        try:
            if getattr(be, "wants_schema", False):
                res = be.complete(step, system, prompt, schema=schema)
            else:
                res = be.complete(step, system, prompt)
            text = res.text
            rec.model = res.model or settings.llm_model
            rec.input_tokens, rec.output_tokens = res.input_tokens, res.output_tokens
            rec.cost_usd = cost_usd(res.input_tokens, res.output_tokens)
            rec.response_text = text[:60000]
            if res.stop_reason == "refusal":
                raise LLMError("the model declined this request (refusal)")
            if res.stop_reason == "max_tokens":
                raise LLMError("output was cut off (max_tokens); keep it shorter")
            obj = schema.model_validate(extract_json(text))
            if check:
                check(obj)
            rec.ok = True
            rec.duration_ms = int((time.monotonic() - t0) * 1000)
            db.commit()
            return obj
        except (ValidationError, ValueError) as exc:
            last_err = _short_error(exc)
        except Exception as exc:  # API/network/refusal: also retried
            last_err = f"{type(exc).__name__}: {exc}"
        rec.error = last_err[:4000]
        rec.duration_ms = int((time.monotonic() - t0) * 1000)
        db.commit()
        # Fresh single-turn request that carries the bad output and the error.
        prompt = (
            user
            + "\n\n<previous_attempt_problem>\nYour previous reply could not be used:\n"
            + last_err[:2000]
            + ("\n\nYour previous reply was:\n" + text[: getattr(be, "retry_context_chars", 6000)] if text else "")
            + "\n\nReply again with ONLY one corrected JSON object that follows the schema exactly.\n"
            "</previous_attempt_problem>"
        )
    raise LLMValidationFailed(step, last_err)


def _short_error(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        parts = []
        for e in exc.errors()[:12]:
            loc = ".".join(str(x) for x in e.get("loc", ()))
            parts.append(f"- {loc}: {e.get('msg')}")
        return "Schema validation failed:\n" + "\n".join(parts)
    return str(exc)
