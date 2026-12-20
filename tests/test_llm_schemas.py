"""Pydantic validation of planner/writer/safety/memory outputs + retry on malformed JSON."""
from datetime import date

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.llm.client import LLMValidationFailed, call_structured, extract_json
from app.llm.pipeline import generate_episode
from app.llm.schemas import MemoryUpdateOutput, PanelOut, PlannerOutput, SafetyOutput, WriterOutput
from app.models import Episode, LLMCall

from . import llm_fixtures as F
from .conftest import ScriptedBackend, make_group


def test_valid_outputs_parse():
    assert PlannerOutput.model_validate(F.planner([1, 2])).title == "The Quick Sync"
    w = WriterOutput.model_validate(F.writer([1, 2]))
    assert len(w.panels) == 4
    assert SafetyOutput.model_validate(F.SAFE).passed
    assert MemoryUpdateOutput.model_validate(F.memory([1, 2])).running_gags[0].key == "network_issue"


def test_planner_needs_4_to_6_beats_and_two_directions():
    p = F.planner([1, 2])
    p["beats"] = p["beats"][:3]
    with pytest.raises(ValidationError):
        PlannerOutput.model_validate(p)
    p = F.planner([1, 2], directions=["only one"])
    with pytest.raises(ValidationError):
        PlannerOutput.model_validate(p)


@pytest.mark.parametrize("mutate", [
    lambda p: p["bubbles"][0].update(text="x" * 91),                       # bubble too long
    lambda p: p["bubbles"].extend([p["bubbles"][0]] * 3),                   # >3 bubbles
    lambda p: p.update(scene="moon_base"),                                   # unknown background
    lambda p: p["characters"][0].update(expression="confused"),             # unknown expression
    lambda p: p["bubbles"][0].update(speaker_member_id=999),                # speaker not in panel
])
def test_writer_panel_rules(mutate):
    p = F.panel(1, 2)
    mutate(p)
    with pytest.raises(ValidationError):
        PanelOut.model_validate(p)


def test_writer_needs_4_to_6_panels():
    w = F.writer([1, 2])
    w["panels"] = w["panels"] * 2  # 8
    with pytest.raises(ValidationError):
        WriterOutput.model_validate(w)


def test_safety_consistency():
    with pytest.raises(ValidationError):
        SafetyOutput.model_validate({"passed": False, "violations": []})
    s = SafetyOutput.model_validate({"passed": True, "violations": [{"panel": 1, "rule": "off_limits"}]})
    assert s.passed is False  # any violation means fail


def test_memory_summary_must_be_short():
    m = F.memory([1])
    m["episode_summary"] = "One. Two. Three. Four. Five. Six."
    with pytest.raises(ValidationError):
        MemoryUpdateOutput.model_validate(m)


def test_extract_json_handles_fences():
    assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json('Sure! {"a": {"b": 2}} hope that helps') == {"a": {"b": 2}}
    with pytest.raises(ValueError):
        extract_json("no json here")


def test_retry_on_malformed_json_then_success(db):
    be = ScriptedBackend({"safety": ["this is not json", '{"passed": false, "violations": []}', F.SAFE]})
    out = call_structured(db, "safety", "sys", "user", SafetyOutput, backend=be)
    assert out.passed
    calls = list(db.scalars(select(LLMCall).order_by(LLMCall.id)))
    assert [c.ok for c in calls] == [False, False, True]
    assert [c.attempt for c in calls] == [1, 2, 3]
    assert all(c.cost_usd > 0 for c in calls)  # tokens + cost logged per call
    # the retry tells the model what was wrong
    assert "previous_attempt_problem" in be.calls[1][2]
    assert "no JSON object" in be.calls[1][2]


def test_gives_up_after_two_retries(db):
    be = ScriptedBackend({"safety": ["nope"]})
    with pytest.raises(LLMValidationFailed):
        call_structured(db, "safety", "sys", "user", SafetyOutput, backend=be)
    assert len(be.calls) == 3


def test_semantic_check_triggers_retry(db):
    g, ms = make_group(db, answers_on=date(2026, 12, 10))
    ids = [m.id for m in ms]
    bad = F.writer(ids)
    bad["panels"][0]["characters"][0]["member_id"] = 4242
    bad["panels"][0]["bubbles"][0]["speaker_member_id"] = 4242
    be = ScriptedBackend({"planner": [F.planner(ids)], "writer": [bad, F.writer(ids)], "safety": [F.SAFE]})
    ep = generate_episode(db, g.id, date(2026, 12, 10), backend=be)
    assert ep.status == "draft"
    writer_calls = [c for c in be.calls if c[0] == "writer"]
    assert len(writer_calls) == 2 and "4242" in writer_calls[1][2]


def test_episode_marked_failed_after_retries(db):
    g, ms = make_group(db, answers_on=date(2026, 12, 10))
    be = ScriptedBackend({"planner": ["{broken"]})
    ep = generate_episode(db, g.id, date(2026, 12, 10), backend=be)
    assert ep.status == "failed"
    assert "planner" in ep.error
    db.refresh(g)
    assert g.last_error  # visible in the admin panel


def test_full_pipeline_with_fake_backend(db):
    g, ms = make_group(db, answers_on=date(2026, 12, 10))
    ep = generate_episode(db, g.id, date(2026, 12, 10))
    assert ep.status == "draft"
    assert 4 <= len(ep.panels) <= 6
    steps = [c.step for c in db.scalars(select(LLMCall).where(LLMCall.episode_id == ep.id))]
    assert steps == ["planner", "writer", "safety"]
    assert db.scalar(select(Episode).where(Episode.id == ep.id)).inputs["answers"]
