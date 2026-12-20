"""Prompt bank (seeded from prompts.yaml) and the daily prompt per group."""
from __future__ import annotations

import hashlib
from datetime import date, timedelta
from pathlib import Path

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import BASE_DIR
from ..models import DailyPrompt, Group, Prompt

PROMPTS_FILE = BASE_DIR.parent / "prompts.yaml"


def load_bank(db: Session, path: Path = PROMPTS_FILE) -> int:
    """Insert prompts from yaml that aren't in the DB yet. Returns number added."""
    data = yaml.safe_load(path.read_text())
    existing = {p.text for p in db.scalars(select(Prompt))}
    added = 0
    for item in data.get("prompts", []):
        text = item["text"] if isinstance(item, dict) else str(item)
        kind = item.get("kind", "general") if isinstance(item, dict) else "general"
        if text not in existing:
            db.add(Prompt(text=text, kind=kind))
            added += 1
    db.commit()
    return added


def pick_prompt(db: Session, group: Group, d: date) -> Prompt:
    active = list(db.scalars(select(Prompt).where(Prompt.active.is_(True)).order_by(Prompt.id)))
    if not active:
        load_bank(db)
        active = list(db.scalars(select(Prompt).where(Prompt.active.is_(True)).order_by(Prompt.id)))
    if not active:
        raise RuntimeError("prompt bank is empty")
    recent_ids = set(
        db.scalars(
            select(DailyPrompt.prompt_id).where(
                DailyPrompt.group_id == group.id, DailyPrompt.date >= d - timedelta(days=45)
            )
        )
    )
    pool = [p for p in active if p.id not in recent_ids] or active
    # deterministic per group+day, so restarts don't change the prompt
    h = int(hashlib.sha256(f"{group.id}:{d.isoformat()}".encode()).hexdigest(), 16)
    return pool[h % len(pool)]


def ensure_daily_prompt(db: Session, group: Group, d: date) -> DailyPrompt:
    dp = db.scalar(select(DailyPrompt).where(DailyPrompt.group_id == group.id, DailyPrompt.date == d))
    if dp:
        return dp
    dp = DailyPrompt(group_id=group.id, date=d, prompt_id=pick_prompt(db, group, d).id)
    db.add(dp)
    db.commit()
    return dp
