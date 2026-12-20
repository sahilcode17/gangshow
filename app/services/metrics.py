"""Pilot metrics, per group per day, plus CSV export."""
from __future__ import annotations

import csv
import io
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Answer, Comment, DailyPrompt, Episode, Event, Group, LLMCall, Membership, Reaction, Share, Veto
from ..timeutil import from_utc_naive, today_ist

COLUMNS = [
    "group_id", "group", "date", "members", "answers", "answer_rate", "episode_id", "episode_status",
    "episode_number", "readers", "read_rate", "finishers", "avg_read_seconds", "reactions", "comments",
    "shares", "shared_panels", "vetoes", "veto_reasons", "episode_llm_cost_usd", "group_llm_cost_usd_that_day",
]


def _ist_date(dt: datetime | None) -> date | None:
    d = from_utc_naive(dt)
    return d.date() if d else None


def members_on(memberships: list[Membership], d: date) -> int:
    n = 0
    for m in memberships:
        if m.status == "pending" or not (m.character_done or m.status in ("left", "deleted", "removed")):
            continue
        j = _ist_date(m.joined_at)
        lft = _ist_date(m.left_at)
        if j and j <= d and (lft is None or lft > d):
            n += 1
    return n


def group_rows(db: Session, group: Group, days: int = 30) -> list[dict[str, Any]]:
    memberships = list(db.scalars(select(Membership).where(Membership.group_id == group.id)))
    first = min([d for d in [_ist_date(group.created_at)] + [e.date for e in db.scalars(select(Episode).where(Episode.group_id == group.id))] if d] or [today_ist()])
    start = max(first, today_ist() - timedelta(days=days - 1))
    eps = {e.date: e for e in db.scalars(select(Episode).where(Episode.group_id == group.id))}
    dps = {dp.date: dp for dp in db.scalars(select(DailyPrompt).where(DailyPrompt.group_id == group.id))}
    calls = list(db.scalars(select(LLMCall).where(LLMCall.group_id == group.id)))
    cost_by_day: dict[date, float] = defaultdict(float)
    cost_by_ep: dict[int, float] = defaultdict(float)
    for c in calls:
        d = _ist_date(c.created_at)
        if d:
            cost_by_day[d] += c.cost_usd
        if c.episode_id:
            cost_by_ep[c.episode_id] += c.cost_usd

    rows = []
    d = start
    while d <= today_ist():
        members = members_on(memberships, d)
        dp = dps.get(d)
        answers = db.scalar(select(func.count()).select_from(Answer).where(Answer.daily_prompt_id == dp.id)) if dp else 0
        ep = eps.get(d)
        row: dict[str, Any] = {
            "group_id": group.id, "group": group.name, "date": d.isoformat(), "members": members,
            "answers": answers, "answer_rate": round(answers / members, 3) if members else 0,
            "episode_id": ep.id if ep else "", "episode_status": ep.status if ep else "",
            "episode_number": ep.number if ep else "", "readers": 0, "read_rate": 0, "finishers": 0,
            "avg_read_seconds": 0, "reactions": 0, "comments": 0, "shares": 0, "shared_panels": "",
            "vetoes": 0, "veto_reasons": "", "episode_llm_cost_usd": round(cost_by_ep.get(ep.id, 0.0), 4) if ep else 0,
            "group_llm_cost_usd_that_day": round(cost_by_day.get(d, 0.0), 4),
        }
        if ep:
            opened = list(db.scalars(select(Event).where(Event.episode_id == ep.id, Event.name == "episode_opened", Event.membership_id.isnot(None))))
            readers = {e.membership_id for e in opened}
            secs: dict[int, float] = defaultdict(float)
            for e in opened:
                secs[e.membership_id] = max(secs[e.membership_id], float((e.data or {}).get("read_seconds", 0)))
            finishers = set(db.scalars(select(Event.membership_id).where(Event.episode_id == ep.id, Event.name == "episode_finished", Event.membership_id.isnot(None))))
            shares = list(db.scalars(select(Share).where(Share.episode_id == ep.id)))
            vetoes = list(db.scalars(select(Veto).where(Veto.episode_id == ep.id)))
            pidx = {p.id: p.idx + 1 for p in ep.panels}
            row.update(
                readers=len(readers),
                read_rate=round(len(readers) / members, 3) if members else 0,
                finishers=len(finishers),
                avg_read_seconds=round(sum(secs.values()) / len(secs), 1) if secs else 0,
                reactions=db.scalar(select(func.count()).select_from(Reaction).where(Reaction.episode_id == ep.id)) or 0,
                comments=db.scalar(select(func.count()).select_from(Comment).where(Comment.episode_id == ep.id)) or 0,
                shares=len(shares),
                shared_panels=" ".join(f"p{pidx.get(s.panel_id, '?')}" for s in shares),
                vetoes=len(vetoes),
                veto_reasons=" | ".join(f"p{pidx.get(v.panel_id, '?')}: {v.reason or '-'}" for v in vetoes),
            )
        rows.append(row)
        d += timedelta(days=1)
    return rows


def all_rows(db: Session, days: int = 30) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for g in db.scalars(select(Group).order_by(Group.id)):
        rows.extend(group_rows(db, g, days))
    return rows


def overall_by_day(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    agg: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for r in rows:
        a = agg[r["date"]]
        for k in ("members", "answers", "readers", "finishers", "reactions", "comments", "shares", "vetoes", "group_llm_cost_usd_that_day"):
            a[k] += float(r[k] or 0)
        if r["episode_id"]:
            a["episodes"] += 1
    out = []
    for d in sorted(agg):
        a = agg[d]
        m = a["members"] or 0
        out.append({
            "date": d, "members": int(m), "answer_rate": round(a["answers"] / m, 3) if m else 0,
            "read_rate": round(a["readers"] / m, 3) if m else 0, "episodes": int(a["episodes"]),
            "reactions_per_episode": round(a["reactions"] / a["episodes"], 2) if a["episodes"] else 0,
            "comments_per_episode": round(a["comments"] / a["episodes"], 2) if a["episodes"] else 0,
            "shares": int(a["shares"]), "vetoes": int(a["vetoes"]), "llm_cost_usd": round(a["group_llm_cost_usd_that_day"], 4),
        })
    return out


def to_csv(rows: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLUMNS, extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow(r)
    return buf.getvalue()


def episode_cost(db: Session, episode_id: int) -> float:
    return round(db.scalar(select(func.coalesce(func.sum(LLMCall.cost_usd), 0.0)).where(LLMCall.episode_id == episode_id)) or 0.0, 4)
