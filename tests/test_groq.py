"""Groq backend (OpenAI-compatible) against a mocked HTTP API."""
import json

import httpx
import pytest

from app.config import settings
from app.llm import client as llm
from app.llm.schemas import SafetyOutput
from app.models import LLMCall

from . import llm_fixtures as F


@pytest.fixture
def groq(monkeypatch):
    monkeypatch.setenv("LLM_MODE", "groq")
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.delenv("LLM_COST_INPUT_PER_MTOK", raising=False)
    monkeypatch.delenv("LLM_COST_OUTPUT_PER_MTOK", raising=False)
    settings.reload()
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    yield
    monkeypatch.undo()
    settings.reload()


def make(responses, seen):
    it = iter(responses)

    def handler(req: httpx.Request):
        seen.append(req)
        status, body, headers = next(it)
        return httpx.Response(status, json=body, headers=headers or {})

    return llm.GroqBackend(http=httpx.Client(transport=httpx.MockTransport(handler)))


def ok(content, finish="stop"):
    return (200, {"model": "openai/gpt-oss-120b", "choices": [{"message": {"content": content}, "finish_reason": finish}],
                  "usage": {"prompt_tokens": 1200, "completion_tokens": 300}}, None)


def test_groq_defaults(groq):
    assert settings.llm_model == "openai/gpt-oss-120b"
    assert settings.llm_cost_input_per_mtok == 0 and settings.llm_cost_output_per_mtok == 0


def test_groq_request_and_logging(db, groq):
    seen = []
    be = make([ok(json.dumps(F.SAFE))], seen)
    out = llm.call_structured(db, "safety", "Reply with JSON.", "check this", SafetyOutput, backend=be)
    assert out.passed
    req = seen[0]
    assert str(req.url) == "https://api.groq.com/openai/v1/chat/completions"
    assert req.headers["authorization"] == "Bearer test-key"
    body = json.loads(req.content)
    rf = body["response_format"]
    assert rf["type"] == "json_schema" and rf["json_schema"]["strict"] is True
    sch = rf["json_schema"]["schema"]
    assert sch["additionalProperties"] is False and set(sch["required"]) == {"passed", "violations"}
    assert body["reasoning_effort"] == "medium"
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    call = db.query(LLMCall).one()
    assert (call.input_tokens, call.output_tokens, call.cost_usd, call.ok) == (1200, 300, 0.0, True)


def test_groq_waits_on_rate_limit(db, groq):
    seen = []
    be = make([(429, {"error": {"message": "rate limit"}}, {"retry-after": "3"}), ok(json.dumps(F.SAFE))], seen)
    assert llm.call_structured(db, "safety", "JSON", "x", SafetyOutput, backend=be).passed
    assert len(seen) == 2
    assert db.query(LLMCall).count() == 1  # waited inside one attempt


def test_groq_json_failure_is_retried_with_feedback(db, groq):
    seen = []
    bad = (400, {"error": {"message": "Failed to generate JSON", "code": "json_validate_failed",
                           "failed_generation": "{passed: yes"}}, None)
    be = make([bad, ok("not json at all"), ok(json.dumps(F.SAFE))], seen)
    assert llm.call_structured(db, "safety", "JSON", "x", SafetyOutput, backend=be).passed
    calls = db.query(LLMCall).order_by(LLMCall.attempt).all()
    assert [c.ok for c in calls] == [False, False, True]
    assert "failed_generation" not in calls[0].error and "{passed: yes" in calls[0].error
    assert "previous_attempt_problem" in json.loads(seen[2].content)["messages"][1]["content"]


def test_groq_truncated_output_counts_as_failure(db, groq):
    seen = []
    be = make([ok('{"passed": tr', finish="length")] * 3, seen)
    with pytest.raises(llm.LLMValidationFailed):
        llm.call_structured(db, "safety", "JSON", "x", SafetyOutput, backend=be)
    assert "max_tokens" in db.query(LLMCall).first().error


def test_groq_needs_key(monkeypatch, groq):
    monkeypatch.setenv("GROQ_API_KEY", "")
    settings.reload()
    with pytest.raises(llm.LLMError):
        llm.GroqBackend()


def test_groq_falls_back_to_json_mode_when_schema_rejected(db, groq):
    seen = []
    unsupported = (400, {"error": {"message": "response_format json_schema not supported", "code": "invalid_request"}}, None)
    be = make([unsupported, ok(json.dumps(F.SAFE)), ok(json.dumps(F.SAFE))], seen)
    assert llm.call_structured(db, "safety", "JSON", "x", SafetyOutput, backend=be).passed
    assert [json.loads(r.content)["response_format"]["type"] for r in seen] == ["json_schema", "json_object"]
    llm.call_structured(db, "safety", "JSON", "x", SafetyOutput, backend=be)  # remembered: straight to json_object
    assert json.loads(seen[2].content)["response_format"]["type"] == "json_object"


def test_strict_schema_shape():
    from app.llm.schemas import WriterOutput

    sch = llm.strict_json_schema(WriterOutput)
    text = json.dumps(sch)
    assert "$ref" not in text and '"default"' not in text

    def keywords(node):  # every schema keyword used, skipping field names inside "properties"
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "properties":
                    for sub in v.values():
                        yield from keywords(sub)
                else:
                    yield k
                    yield from keywords(v)
        elif isinstance(node, list):
            for x in node:
                yield from keywords(x)

    assert "title" not in set(keywords(sch))
    panel = sch["properties"]["panels"]["items"]
    assert panel["properties"]["bubbles"]["maxItems"] == 3
    expr = panel["properties"]["characters"]["items"]["properties"]["expression"]
    assert "smug" in json.dumps(expr)


def test_strict_schema_keeps_every_field():
    from app.llm.schemas import MemoryUpdateOutput, PlannerOutput, SafetyOutput, SinglePanelOutput, WriterOutput

    for model in (PlannerOutput, WriterOutput, SinglePanelOutput, SafetyOutput, MemoryUpdateOutput):
        sch = llm.strict_json_schema(model)
        assert set(sch["properties"]) == set(model.model_fields), model.__name__
    assert "title" in llm.strict_json_schema(PlannerOutput)["required"]
