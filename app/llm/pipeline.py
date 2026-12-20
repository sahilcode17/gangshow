"""Nightly episode pipeline: planner -> writer -> safety (-> one rewrite) ; memory update on approval."""
from __future__ import annotations

import json
import logging
import traceback
from datetime import date, timedelta
from typing import Any

from jinja2 import Environment, FileSystemLoader
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..comic import BACKGROUNDS, effective_roast_level
from ..config import BASE_DIR
from ..models import AdminAlert, Answer, DailyPrompt, Episode, Group, Membership, Panel, SundayVote
from ..safety_rules import OFF_LIMITS_TOPICS, members_involved, note_is_safe, rule_violations
from ..services import memory as memory_svc
from ..services.season import ensure_season, is_finale, season_day
from ..timeutil import publish_at_for, to_utc_naive, utcnow
from .client import Backend, call_structured
from .schemas import (
    MemoryUpdateOutput,
    PanelOut,
    PlannerOutput,
    SafetyOutput,
    SinglePanelOutput,
    WriterOutput,
)

log = logging.getLogger("gangshow.pipeline")
PROMPTS_DIR = BASE_DIR / "prompts"
_env = Environment(loader=FileSystemLoader(str(PROMPTS_DIR)), autoescape=False, trim_blocks=False)
SPLIT = "=== USER ==="


def render_prompt(name: str, **kw: Any) -> tuple[str, str]:
    text = _env.get_template(name).render(backgrounds=BACKGROUNDS, **kw)
    if SPLIT not in text:
        raise RuntimeError(f"prompt {name} has no '{SPLIT}' separator")
    system, user = text.split(SPLIT, 1)
    return system.strip(), user.strip()


def _j(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=1, default=str)


# ------------------------------------------------------------------ context
def cast_members(db: Session, group_id: int) -> list[Membership]:
    return list(
        db.scalars(
            select(Membership)
            .where(Membership.group_id == group_id, Membership.status == "active", Membership.character_done.is_(True))
            .order_by(Membership.id)
        )
    )


def character_sheet(m: Membership, notes: list[str] | None = None) -> dict[str, Any]:
    return {
        "member_id": m.id,
        "name": m.display_name,
        "traits": list(m.traits or []) + ([m.custom_trait] if m.custom_trait else []),
        "roast_level": m.roast_level,
        "off_limits": list(m.off_limits or []),
        "off_limits_labels": [OFF_LIMITS_TOPICS.get(t, t) for t in (m.off_limits or [])],
        "off_limits_text": m.off_limits_text or "",
        "show_notes": notes or [],
    }


def build_context(db: Session, group: Group, ep_date: date, admin_note: str = "") -> dict[str, Any]:
    ensure_season(group, ep_date)
    db.flush()
    cast = cast_members(db, group.id)
    departures = list(
        db.scalars(
            select(Membership).where(
                Membership.group_id == group.id, Membership.status == "left",
                Membership.exit_written.is_(False), Membership.character_done.is_(True),
            )
        )
    )
    mem = memory_svc.current_data(db, group.id)
    ids = {m.id for m in cast} | {m.id for m in departures}
    mem_slice = memory_svc.for_prompt(mem, ids)
    arc = mem_slice.get("season_arc") or {}
    if arc.get("season") not in (None, group.season_number):
        mem_slice["season_arc"] = {"premise": "", "stage": "new season", "progress": []}
    notes = mem_slice.pop("character_notes", {})

    dp = db.scalar(select(DailyPrompt).where(DailyPrompt.group_id == group.id, DailyPrompt.date == ep_date))
    answers: list[dict[str, Any]] = []
    answered_ids: set[int] = set()
    if dp:
        for a in db.scalars(select(Answer).where(Answer.daily_prompt_id == dp.id).order_by(Answer.id)):
            if a.membership_id not in {m.id for m in cast}:
                continue
            answered_ids.add(a.membership_id)
            answers.append({
                "answer_id": a.id,
                "member_id": a.membership_id,
                "name": a.membership.display_name,
                "answer": a.text,
                "photo": ({"answer_id": a.id, "caption": a.photo_caption or "(no caption)"} if a.photo_key else None),
            })

    day = season_day(group, ep_date)
    publish_day = ep_date + timedelta(days=1)
    return {
        "group_name": group.name,
        "language": group.language,
        "date": ep_date.isoformat(),
        "weekday": ep_date.strftime("%A"),
        "prompt": dp.prompt.text if dp else None,
        "cast": [character_sheet(m, notes.get(str(m.id))) for m in cast],
        "skipped": [{"member_id": m.id, "name": m.display_name} for m in cast if m.id not in answered_ids],
        "answers": answers,
        "departures": [{"member_id": m.id, "name": m.display_name} for m in departures],
        "memory": mem_slice,
        "season": {
            "number": group.season_number,
            "day": day,
            "length": group.season_length_days,
            "is_premiere": day == 1,
            "is_finale": is_finale(group, ep_date),
        },
        "vote_result": winning_direction(db, group.id, ep_date),
        "propose_directions": publish_day.weekday() == 6,  # episode publishes on Sunday
        "admin_note": admin_note or "",
    }


def winning_direction(db: Session, group_id: int, ep_date: date) -> str | None:
    from ..services.votes import close_due_votes

    close_due_votes(db, group_id=group_id)
    v = db.scalar(
        select(SundayVote)
        .where(
            SundayVote.group_id == group_id, SundayVote.status == "closed",
            SundayVote.vote_date <= ep_date, SundayVote.vote_date >= ep_date - timedelta(days=6),
        )
        .order_by(SundayVote.vote_date.desc())
    )
    if v and v.winner_idx is not None and v.winner_idx < len(v.options):
        return v.options[v.winner_idx]
    return None


# ------------------------------------------------------------------ helpers
def _names(ctx: dict[str, Any]) -> dict[int, str]:
    d = {c["member_id"]: c["name"] for c in ctx["cast"]}
    d.update({c["member_id"]: c["name"] for c in ctx.get("departures", [])})
    return d


def episode_for_prompt(panels: list[dict[str, Any]], ctx: dict[str, Any], title: str = "", cliffhanger: str = "") -> dict[str, Any]:
    names = _names(ctx)
    roast = {c["member_id"]: c["roast_level"] for c in ctx["cast"]}
    out = []
    for i, p in enumerate(panels, start=1):
        involved = members_involved(p, names)
        out.append({
            "panel": i,
            "scene": p.get("scene"),
            "caption": p.get("caption"),
            "sfx": p.get("sfx"),
            "characters": [
                {"member_id": c["member_id"], "name": names.get(c["member_id"], "?"), "expression": c.get("expression"), "pose": c.get("pose")}
                for c in p.get("characters", [])
            ],
            "bubbles": [
                {"speaker": names.get(b.get("speaker_member_id"), "off-screen voice") if b.get("speaker_member_id") else "off-screen voice",
                 "speaker_member_id": b.get("speaker_member_id"), "text": b.get("text"), "kind": b.get("kind", "speech")}
                for b in p.get("bubbles", [])
            ],
            "photo": ({"answer_id": p["photo_answer_id"], "caption": p.get("photo_caption", "")} if p.get("photo_answer_id") else None),
            "members_involved": sorted(involved),
            "effective_roast_level": effective_roast_level(involved & set(roast), roast),
        })
    return {"title": title, "panels": out, "cliffhanger": cliffhanger}


def _check_ids(ctx: dict[str, Any], panels: list[PanelOut]) -> None:
    allowed = set(_names(ctx))
    photo_ids = {a["answer_id"] for a in ctx["answers"] if a.get("photo")}
    for i, p in enumerate(panels, start=1):
        for c in p.characters:
            if c.member_id not in allowed:
                raise ValueError(f"panel {i}: member_id {c.member_id} is not in the cast. Allowed: {sorted(allowed)}")
        if p.photo_answer_id is not None and p.photo_answer_id not in photo_ids:
            raise ValueError(f"panel {i}: photo_answer_id {p.photo_answer_id} is not an answer with a photo. Allowed: {sorted(photo_ids)} or null")


def _panel_dicts(panels: list[PanelOut], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    captions = {a["answer_id"]: (a["photo"] or {}).get("caption", "") for a in ctx["answers"] if a.get("photo")}
    out = []
    for p in panels:
        d = p.model_dump()
        if d.get("photo_answer_id"):
            d["photo_caption"] = captions.get(d["photo_answer_id"], "")
        out.append(d)
    return out


# ------------------------------------------------------------------ steps
def run_planner(db, ctx, ep, backend=None) -> PlannerOutput:
    system, user = render_prompt("planner.md", ctx=ctx, context_json=_j(ctx))
    allowed = set(_names(ctx))

    def check(p: PlannerOutput) -> None:
        if p.main_member_id is not None and p.main_member_id not in allowed:
            raise ValueError(f"main_member_id {p.main_member_id} not in cast {sorted(allowed)}")
        for b in p.beats:
            bad = [m for m in b.characters if m not in allowed]
            if bad:
                raise ValueError(f"beat {b.panel}: unknown member ids {bad}; allowed {sorted(allowed)}")
        if ctx["propose_directions"] and not p.next_week_directions:
            raise ValueError("next_week_directions must contain exactly 2 options tonight")

    return call_structured(db, "planner", system, user, PlannerOutput, group_id=ep.group_id, episode_id=ep.id, check=check, backend=backend)


def run_writer(db, ctx, plan: PlannerOutput, ep, violations=None, backend=None) -> WriterOutput:
    system, user = render_prompt(
        "writer.md", ctx=ctx, context_json=_j(ctx), plan_json=_j(plan.model_dump()),
        violations_json=_j(violations) if violations else "",
    )
    return call_structured(
        db, "writer" if not violations else "writer_rewrite", system, user, WriterOutput,
        group_id=ep.group_id, episode_id=ep.id, check=lambda w: _check_ids(ctx, w.panels), backend=backend,
    )


def review(db, ctx, panels: list[dict[str, Any]], ep, title="", cliffhanger="", backend=None) -> dict[str, Any]:
    """LLM safety review + deterministic rules. Returns {passed, violations}."""
    system, user = render_prompt(
        "safety.md", cast_json=_j(ctx["cast"]), episode_json=_j(episode_for_prompt(panels, ctx, title, cliffhanger))
    )
    res = call_structured(db, "safety", system, user, SafetyOutput, group_id=ep.group_id, episode_id=ep.id, backend=backend)
    violations = [dict(v.model_dump(), source="llm") for v in res.violations]
    violations += rule_violations(panels, ctx["cast"])
    return {"passed": not violations, "violations": violations}


def next_number(db: Session, ep: Episode) -> int:
    nums = db.scalars(
        select(Episode.number).where(
            Episode.group_id == ep.group_id, Episode.season_number == ep.season_number,
            Episode.id != ep.id, Episode.status.notin_(["failed", "skipped"]), Episode.date < ep.date,
        )
    )
    return max([n for n in nums if n] or [0]) + 1


def alert(db: Session, kind: str, message: str, group_id=None, episode_id=None) -> None:
    db.add(AdminAlert(kind=kind, message=message[:2000], group_id=group_id, episode_id=episode_id))


def generate_episode(db: Session, group_id: int, ep_date: date, admin_note: str = "", backend: Backend | None = None) -> Episode:
    group = db.get(Group, group_id)
    if group is None:
        raise ValueError(f"group {group_id} not found")
    ep = db.scalar(select(Episode).where(Episode.group_id == group_id, Episode.date == ep_date))
    if ep and ep.status in ("approved", "published"):
        raise ValueError("episode already approved/published; it can't be regenerated as a whole")
    if ep is None:
        ep = Episode(group_id=group_id, date=ep_date)
        db.add(ep)
    ep.status, ep.error, ep.admin_note = "generating", None, admin_note or ""
    ep.updated_at = utcnow()
    db.commit()
    ep_id = ep.id
    try:
        ctx = build_context(db, group, ep_date, admin_note)
        if not ctx["cast"]:
            raise ValueError("this group has no active cast members yet")
        ep.inputs = ctx
        ep.season_number = group.season_number
        ep.is_finale = ctx["season"]["is_finale"]
        ep.publish_at = to_utc_naive(publish_at_for(ep_date))
        ep.number = next_number(db, ep)
        db.commit()

        plan = run_planner(db, ctx, ep, backend)
        ep.plan = plan.model_dump()
        db.commit()

        draft = run_writer(db, ctx, plan, ep, backend=backend)
        panels = _panel_dicts(draft.panels, ctx)
        first = review(db, ctx, panels, ep, draft.title, draft.cliffhanger, backend)
        attempts = [first]
        if not first["passed"]:
            draft = run_writer(db, ctx, plan, ep, violations=first["violations"], backend=backend)
            panels = _panel_dicts(draft.panels, ctx)
            attempts.append(review(db, ctx, panels, ep, draft.title, draft.cliffhanger, backend))
        final = attempts[-1]

        ep.panels.clear()
        db.flush()
        for i, p in enumerate(panels):
            ep.panels.append(Panel(idx=i, data=p))
        ep.title, ep.cliffhanger = draft.title, draft.cliffhanger
        ep.safety = {"passed": final["passed"], "violations": final["violations"], "attempts": attempts, "rewritten": len(attempts) > 1}
        ep.status = "draft" if final["passed"] else "needs_review"
        ep.updated_at = utcnow()
        if ctx["propose_directions"] and plan.next_week_directions:
            upsert_vote(db, group_id, ep, ep_date + timedelta(days=1), plan.next_week_directions)
        group.last_error = None
        if ep.status == "needs_review":
            alert(db, "needs_review", f"{group.name}: episode for {ep_date} failed safety twice.", group_id, ep.id)
        db.commit()
        return ep
    except Exception as exc:  # never crash the caller; mark failed for admin attention
        log.exception("generation failed for group %s on %s", group_id, ep_date)
        db.rollback()
        ep = db.get(Episode, ep_id)
        group = db.get(Group, group_id)
        msg = f"{type(exc).__name__}: {exc}"
        ep.status, ep.error, ep.updated_at = "failed", msg + "\n\n" + traceback.format_exc()[-3000:], utcnow()
        group.last_error, group.last_error_at = f"{ep_date}: {msg}"[:2000], utcnow()
        alert(db, "generation_failed", f"{group.name}: {msg}", group_id, ep_id)
        db.commit()
        return ep


def upsert_vote(db: Session, group_id: int, ep: Episode, vote_date: date, options: list[str]) -> None:
    v = db.scalar(select(SundayVote).where(SundayVote.group_id == group_id, SundayVote.vote_date == vote_date))
    if v is None:
        db.add(SundayVote(group_id=group_id, episode_id=ep.id, vote_date=vote_date, options=list(options)))
    elif v.status == "open":
        from ..models import Ballot

        if not db.scalar(select(Ballot.id).where(Ballot.vote_id == v.id).limit(1)):
            v.options = list(options)
            v.episode_id = ep.id


# ------------------------------------------------------------------ single panel
def regenerate_panel(db: Session, ep: Episode, panel: Panel, note: str = "", backend: Backend | None = None) -> Panel:
    ctx = dict(ep.inputs or {})
    if not ctx.get("cast"):
        raise ValueError("episode has no stored inputs")
    current = [p.data for p in ep.panels]
    system, user = render_prompt(
        "writer_panel.md", ctx=ctx, context_json=_j(ctx),
        episode_json=_j(episode_for_prompt(current, ctx, ep.title, ep.cliffhanger)),
        panel_number=panel.idx + 1, admin_note=note,
    )
    out = call_structured(
        db, "panel_rewrite", system, user, SinglePanelOutput, group_id=ep.group_id, episode_id=ep.id,
        check=lambda o: _check_ids(ctx, [o.panel]), backend=backend,
    )
    panel.data = _panel_dicts([out.panel], ctx)[0]
    db.flush()
    result = review(db, ctx, [p.data for p in ep.panels], ep, ep.title, ep.cliffhanger, backend)
    ep.safety = dict(ep.safety or {}, passed=result["passed"], violations=result["violations"])
    if ep.status in ("draft", "needs_review"):
        ep.status = "draft" if result["passed"] else "needs_review"
    ep.updated_at = utcnow()
    db.commit()
    return panel


# ------------------------------------------------------------------ memory
def update_memory(db: Session, ep: Episode, backend: Backend | None = None) -> None:
    """Run after an episode is approved (finalised, including admin edits)."""
    group = db.get(Group, ep.group_id)
    ctx = ep.inputs or {}
    cast = cast_members(db, group.id)
    departed_ids = {d["member_id"] for d in ctx.get("departures", [])}
    sheets = [character_sheet(m) for m in cast]
    sheet_by_id = {s["member_id"]: s for s in sheets}
    mem = memory_svc.current_data(db, group.id)
    panels = [p.data for p in ep.panels if not p.removed]
    ctx_for_names = {"cast": sheets, "departures": ctx.get("departures", [])}
    system, user = render_prompt(
        "memory.md", cast_json=_j(sheets), memory_json=_j(memory_svc.for_prompt(mem, set(sheet_by_id))),
        episode_json=_j(episode_for_prompt(panels, ctx_for_names, ep.title, ep.cliffhanger)), episode_number=ep.number,
    )
    out = call_structured(db, "memory", system, user, MemoryUpdateOutput, group_id=group.id, episode_id=ep.id, backend=backend)

    # merge into a new version
    mem["episodes"].append({"episode_id": ep.id, "number": ep.number, "season": ep.season_number, "title": ep.title, "summary": out.episode_summary})
    new_keys = set()
    gags = []
    for g in out.running_gags[:10]:
        gd = g.model_dump()
        gd["member_ids"] = [m for m in gd["member_ids"] if m in sheet_by_id]
        gd["active"] = True
        if g.key in out.gags_used:
            gd["last_used_episode"] = ep.number
        new_keys.add(g.key)
        gags.append(gd)
    for old in mem.get("running_gags", []):
        if old.get("key") not in new_keys:
            old["active"] = False
            gags.append(old)
    mem["running_gags"] = gags
    notes = dict(mem.get("character_notes", {}))
    for cn in out.character_notes:
        s = sheet_by_id.get(cn.member_id)
        if not s:
            continue
        notes[str(cn.member_id)] = [n for n in cn.notes if note_is_safe(n, s["off_limits"], s["off_limits_text"])][:8]
    mem["character_notes"] = notes
    arc = out.season_arc.model_dump()
    arc["season"] = ep.season_number
    mem["season_arc"] = arc
    memory_svc.save(db, group.id, mem, f"after S{ep.season_number}E{ep.number}: {ep.title}", ep.id)
    ep.memory_updated = True
    if departed_ids:
        for m in db.scalars(select(Membership).where(Membership.id.in_(departed_ids))):
            m.exit_written = True
    db.commit()
