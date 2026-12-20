from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Episode


def renumber_on_publish(db: Session, ep: Episode) -> None:
    """Episode numbers count published episodes in the season, in date order."""
    prev = db.scalars(
        select(Episode.number).where(
            Episode.group_id == ep.group_id, Episode.season_number == ep.season_number,
            Episode.status == "published", Episode.date < ep.date, Episode.id != ep.id,
        )
    )
    ep.number = max([n for n in prev if n] or [0]) + 1
