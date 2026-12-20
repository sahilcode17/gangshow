"""Versioned group memory (structured JSON + full version history)."""
from __future__ import annotations

import copy
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import GroupMemory

EMPTY_MEMORY: dict[str, Any] = {
    "episodes": [],  # [{episode_id, number, season, title, summary}]
    "running_gags": [],  # [{key, description, member_ids, times_used, last_used_episode, active}]
    "character_notes": {},  # {"<member_id>": [notes]}
    "season_arc": {"premise": "", "stage": "", "progress": []},
}


def current(db: Session, group_id: int) -> GroupMemory | None:
    return db.scalar(
        select(GroupMemory).where(GroupMemory.group_id == group_id).order_by(GroupMemory.version.desc()).limit(1)
    )


def current_data(db: Session, group_id: int) -> dict[str, Any]:
    row = current(db, group_id)
    data = copy.deepcopy(row.data) if row else copy.deepcopy(EMPTY_MEMORY)
    for k, v in EMPTY_MEMORY.items():
        data.setdefault(k, copy.deepcopy(v))
    return data


def save(db: Session, group_id: int, data: dict[str, Any], reason: str, episode_id: int | None = None) -> GroupMemory:
    last = db.scalar(select(func.max(GroupMemory.version)).where(GroupMemory.group_id == group_id)) or 0
    row = GroupMemory(group_id=group_id, version=last + 1, data=data, reason=reason[:200], episode_id=episode_id)
    db.add(row)
    db.flush()
    return row


def rollback(db: Session, group_id: int, to_version: int) -> GroupMemory:
    old = db.scalar(select(GroupMemory).where(GroupMemory.group_id == group_id, GroupMemory.version == to_version))
    if old is None:
        raise ValueError("no such memory version")
    return save(db, group_id, copy.deepcopy(old.data), f"rollback to v{to_version}")


def history(db: Session, group_id: int) -> list[GroupMemory]:
    return list(
        db.scalars(select(GroupMemory).where(GroupMemory.group_id == group_id).order_by(GroupMemory.version.desc()))
    )


def for_prompt(data: dict[str, Any], member_ids: set[int]) -> dict[str, Any]:
    """The slice of memory the planner/writer get: last 3 summaries, active gags, notes, arc."""
    return {
        "last_3_episodes": data.get("episodes", [])[-3:],
        "running_gags": [g for g in data.get("running_gags", []) if g.get("active", True)][:10],
        "character_notes": {k: v for k, v in data.get("character_notes", {}).items() if int(k) in member_ids},
        "season_arc": data.get("season_arc", {}),
    }
