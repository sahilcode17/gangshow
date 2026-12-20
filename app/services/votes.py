from __future__ import annotations

from collections import Counter

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Ballot, SundayVote
from ..timeutil import today_ist


def tally(db: Session, vote: SundayVote) -> list[int]:
    counts = Counter(db.scalars(select(Ballot.option_idx).where(Ballot.vote_id == vote.id)))
    return [counts.get(i, 0) for i in range(len(vote.options))]


def close_vote(db: Session, vote: SundayVote) -> None:
    counts = tally(db, vote)
    vote.winner_idx = max(range(len(counts)), key=lambda i: (counts[i], -i)) if counts else None
    vote.status = "closed"


def close_due_votes(db: Session, group_id: int | None = None) -> None:
    """Votes are open on their Sunday (IST). Close any from earlier days."""
    q = select(SundayVote).where(SundayVote.status == "open", SundayVote.vote_date < today_ist())
    if group_id is not None:
        q = q.where(SundayVote.group_id == group_id)
    for v in db.scalars(q):
        close_vote(db, v)
    db.flush()


def open_vote(db: Session, group_id: int) -> SundayVote | None:
    return db.scalar(
        select(SundayVote).where(
            SundayVote.group_id == group_id, SundayVote.status == "open", SundayVote.vote_date == today_ist()
        )
    )
