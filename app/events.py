"""First-party analytics: a simple events table."""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from .models import Event

EVENT_NAMES = {
    "prompt_viewed",
    "answer_submitted",
    "episode_opened",
    "episode_finished",
    "reaction_added",
    "comment_added",
    "panel_shared",
    "panel_vetoed",
    "vote_cast",
    "settings_changed",
}


def track(
    db: Session,
    name: str,
    membership_id: int | None = None,
    group_id: int | None = None,
    episode_id: int | None = None,
    **data: Any,
) -> Event:
    if name not in EVENT_NAMES:
        raise ValueError(f"unknown event {name}")
    ev = Event(name=name, membership_id=membership_id, group_id=group_id, episode_id=episode_id, data=data)
    db.add(ev)
    return ev
