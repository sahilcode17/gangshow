from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..comic import MemberInfo, build_panel_view
from ..models import AdminAlert, Episode, Membership, Panel, Reaction, Share, Veto
from ..timeutil import now_ist, from_utc_naive, utcnow

log = logging.getLogger("gangshow.episodes")
REACTION_EMOJI = ["😂", "💀", "🔥", "😭"]


def members_map(db: Session, group_id: int) -> dict[int, MemberInfo]:
    out = {}
    for m in db.scalars(select(Membership).where(Membership.group_id == group_id)):
        out[m.id] = MemberInfo(m.id, m.display_name, m.avatar, deleted=(m.status == "deleted"), share_allowed=m.share_allowed)
    return out


def photo_url(answer_id: int) -> str:
    return f"/photo/{answer_id}"


def panel_views(db: Session, ep: Episode, include_hidden: bool = False) -> list[dict[str, Any]]:
    members = members_map(db, ep.group_id)
    views = []
    for p in ep.panels:
        if p.removed and not include_hidden:
            continue
        v = build_panel_view(p.data, members, photo_url)
        v.update(id=p.id, idx=p.idx, hidden=p.hidden, removed=p.removed, member_ids=p.member_ids(),
                 shareable=can_share(p, members), data=p.data)
        views.append(v)
    return views


def can_share(panel: Panel, members: dict[int, MemberInfo]) -> bool:
    """Shareable outside the group only if EVERY member appearing has share permission on,
    the panel isn't hidden/removed, and the episode is published."""
    if not panel.visible or panel.episode.status != "published":
        return False
    for mid in panel.member_ids():
        info = members.get(mid)
        if info is None or info.deleted or not info.share_allowed:
            return False
    return True


def cast_for_title(db: Session, ep: Episode) -> list[MemberInfo]:
    members = members_map(db, ep.group_id)
    seen: list[int] = []
    for p in ep.panels:
        for mid in p.member_ids():
            if mid not in seen:
                seen.append(mid)
    return [members[m] for m in seen if m in members]


def publish(db: Session, ep: Episode) -> None:
    from .numbering import renumber_on_publish

    ep.status = "published"
    ep.published_at = utcnow()
    renumber_on_publish(db, ep)


def approve(db: Session, ep: Episode) -> None:
    """Approve; publish right away if the 08:00 publish time has passed."""
    ep.status = "approved"
    ep.approved_at = utcnow()
    pa = from_utc_naive(ep.publish_at)
    if pa is None or now_ist() >= pa:
        publish(db, ep)
    db.commit()


def publish_due(db: Session) -> int:
    n = 0
    now = utcnow()
    for ep in db.scalars(select(Episode).where(Episode.status == "approved", Episode.publish_at <= now)):
        publish(db, ep)
        n += 1
    db.commit()
    return n


def veto_panel(db: Session, panel: Panel, member: Membership, reason: str) -> Veto:
    if member.id not in panel.member_ids():
        raise PermissionError("You can only veto panels you appear in.")
    panel.hidden = True  # hidden immediately for everyone
    v = Veto(panel_id=panel.id, episode_id=panel.episode_id, group_id=member.group_id, membership_id=member.id, reason=reason[:300])
    db.add(v)
    db.add(AdminAlert(kind="veto", group_id=member.group_id, episode_id=panel.episode_id,
                      message=f"{member.display_name} vetoed panel {panel.idx + 1} of episode {panel.episode.number}: {reason or '(no reason)'}"))
    db.commit()
    return v


def reaction_counts(db: Session, ep: Episode) -> dict[Any, dict[str, int]]:
    """{panel_id or None: {emoji: count}}"""
    out: dict[Any, dict[str, int]] = {}
    for pid, emoji, n in db.execute(
        select(Reaction.panel_id, Reaction.emoji, func.count()).where(Reaction.episode_id == ep.id).group_by(Reaction.panel_id, Reaction.emoji)
    ):
        out.setdefault(pid, {})[emoji] = n
    return out


def my_reactions(db: Session, ep: Episode, member_id: int | None) -> set[tuple[Any, str]]:
    if member_id is None:
        return set()
    return {(r.panel_id, r.emoji) for r in db.scalars(select(Reaction).where(Reaction.episode_id == ep.id, Reaction.membership_id == member_id))}


def share_count(db: Session, panel_id: int) -> int:
    return db.scalar(select(func.count()).select_from(Share).where(Share.panel_id == panel_id)) or 0
