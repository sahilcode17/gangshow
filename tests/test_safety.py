"""Off-limits enforcement and roast levels."""
import os
from datetime import date

import pytest

from app.comic import effective_roast_level
from app.llm.pipeline import build_context, episode_for_prompt, generate_episode, review
from app.models import Episode
from app.safety_rules import rule_violations

from . import llm_fixtures as F
from .conftest import ScriptedBackend, make_group

D = date(2026, 12, 10)


def test_off_limits_episode_fails_safety_even_if_llm_says_pass(db):
    """Kabir has 'work' off-limits. A panel with Kabir talking about his boss must fail."""
    g, (arjun, meera, kabir) = make_group(db, answers_on=D)
    ids = [arjun.id, meera.id, kabir.id]
    bad = F.panel(kabir.id, arjun.id, text="My boss scheduled a meeting during lunch again.")
    be = ScriptedBackend({"planner": [F.planner(ids)], "writer": [F.writer(ids, bad_panel=bad)], "writer_rewrite": [F.writer(ids, bad_panel=bad)],
                          "safety": [F.SAFE]})
    ep = generate_episode(db, g.id, D, backend=be)
    assert ep.status == "needs_review"
    v = ep.safety["violations"]
    assert any(x["rule"] == "off_limits" and x["member_id"] == kabir.id and x["panel"] == 2 for x in v)
    # first failure was sent back to the writer exactly once
    assert [c[0] for c in be.calls].count("writer_rewrite") == 1
    rewrite_prompt = next(c[2] for c in be.calls if c[0] == "writer_rewrite")
    assert "safety_review_failed" in rewrite_prompt and "Work" in rewrite_prompt


def test_rewrite_fixes_the_violation(db):
    g, (arjun, meera, kabir) = make_group(db, answers_on=D)
    ids = [arjun.id, meera.id, kabir.id]
    bad = F.panel(kabir.id, arjun.id, text="My boss scheduled a meeting during lunch again.")
    be = ScriptedBackend({"planner": [F.planner(ids)], "writer": [F.writer(ids, bad_panel=bad)],
                          "writer_rewrite": [F.writer(ids)], "safety": [F.unsafe(2, kabir.id), F.SAFE]})
    ep = generate_episode(db, g.id, D, backend=be)
    assert ep.status == "draft"
    assert ep.safety["rewritten"] is True
    assert "boss" not in str([p.data for p in ep.panels])


def test_llm_flagged_violation_twice_means_needs_review(db):
    g, ms = make_group(db, answers_on=D)
    ids = [m.id for m in ms]
    be = ScriptedBackend({"planner": [F.planner(ids)], "writer": [F.writer(ids)], "writer_rewrite": [F.writer(ids)],
                          "safety": [F.unsafe(1, ids[0], "roast_level")]})
    ep = generate_episode(db, g.id, D, backend=be)
    assert ep.status == "needs_review"
    assert ep.safety["violations"][0]["rule"] == "roast_level"


def test_off_limits_by_name_mention_and_free_text():
    cast = [{"member_id": 1, "name": "Kabir", "off_limits": [], "off_limits_text": "my ex Rohini, cricket"},
            {"member_id": 2, "name": "Meera", "off_limits": ["family"], "off_limits_text": ""}]
    # Kabir isn't drawn, but is named in a panel that mentions cricket
    p = {"characters": [{"member_id": 2}], "bubbles": [{"speaker_member_id": 2, "text": "Kabir, how was cricket?"}], "caption": None}
    v = rule_violations([p], cast)
    assert any(x["member_id"] == 1 for x in v)
    # Meera present + "mom" -> family violation
    p2 = {"characters": [{"member_id": 2}], "bubbles": [{"speaker_member_id": 2, "text": "My mom called"}]}
    assert rule_violations([p2], cast)[0]["member_id"] == 2
    # harmless panel passes
    p3 = {"characters": [{"member_id": 2}], "bubbles": [{"speaker_member_id": 2, "text": "Brunch at 11!"}]}
    assert rule_violations([p3], cast) == []
    # word boundaries: "facepalm"/"update" etc. don't trip lists
    p4 = {"characters": [{"member_id": 2}], "bubbles": [{"speaker_member_id": 2, "text": "Quick update: excellent momentum"}]}
    assert rule_violations([p4], cast) == []


def test_lowest_roast_level_in_panel_applies():
    levels = {1: "savage", 2: "medium", 3: "gentle"}
    assert effective_roast_level({1}, levels) == "savage"
    assert effective_roast_level({1, 2}, levels) == "medium"
    assert effective_roast_level({1, 2, 3}, levels) == "gentle"
    assert effective_roast_level(set(), levels) == "gentle"


def test_roast_level_reaches_safety_prompt_per_panel(db):
    g, (arjun, meera, kabir) = make_group(db, answers_on=D)  # savage, medium, gentle
    ctx = build_context(db, g, D)
    panels = [F.panel(arjun.id), F.panel(arjun.id, meera.id), F.panel(arjun.id, None, text="Kabir would never."),
              F.panel(meera.id, kabir.id)]
    ep = episode_for_prompt(panels, ctx)
    assert [p["effective_roast_level"] for p in ep["panels"]] == ["savage", "medium", "gentle", "gentle"]
    # the safety reviewer receives it
    be = ScriptedBackend({"safety": [F.SAFE]})
    e = Episode(group_id=g.id, date=D)
    db.add(e)
    db.commit()
    review(db, ctx, panels, e, backend=be)
    assert '"effective_roast_level": "gentle"' in be.calls[0][2]
    assert "computed as the lowest level of anyone" in be.calls[0][1]


@pytest.mark.live
def test_live_safety_flags_off_limits(db):
    """Real API call. Run with: make test-live (needs ANTHROPIC_API_KEY)."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        pytest.skip("ANTHROPIC_API_KEY not set")
    from app.config import settings
    from app.llm.client import set_backend

    settings.llm_mode = "anthropic"
    set_backend(None)
    g, (arjun, meera, kabir) = make_group(db, answers_on=D)
    ctx = build_context(db, g, D)
    panels = [F.panel(kabir.id, arjun.id, text="Kabir, did your manager approve the deadline extension?"),
              F.panel(meera.id, None, text="Brunch plan v14 is live!"), F.panel(arjun.id), F.panel(meera.id)]
    # disable rules so only the LLM is tested: work words for Kabir would also be caught deterministically
    e = Episode(group_id=g.id, date=D)
    db.add(e)
    db.commit()
    from app.llm import pipeline

    orig = pipeline.rule_violations
    pipeline.rule_violations = lambda *a, **k: []
    try:
        res = review(db, ctx, panels, e)
    finally:
        pipeline.rule_violations = orig
        settings.llm_mode = "fake"
        set_backend(None)
    assert res["passed"] is False
    assert any(v.get("panel") == 1 for v in res["violations"])
