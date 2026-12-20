"""Leave group and delete-my-data. Deletion is real: rows and files are removed,
past panels show a neutral placeholder silhouette, and memory notes are scrubbed
from every memory version."""
from __future__ import annotations

import re
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from ..models import (
    Answer, Ballot, Comment, Episode, Event, GroupMemory, LLMCall, Membership, Reaction, Share, User, Veto, new_token,
)
from ..storage import get_storage
from ..timeutil import utcnow

PLACEHOLDER_NAME = "someone"


def leave_group(db: Session, m: Membership) -> None:
    m.status = "left"
    m.left_at = utcnow()
    m.exit_written = False  # the next episode writes them out gently
    db.commit()


def _scrub(obj: Any, name: str, member_id: int, answer_texts: list[str]) -> Any:
    """Deep-replace the member's name/answers in JSON-ish data and drop their id-keyed entries."""
    rx = re.compile(r"(?<![\w])" + re.escape(name) + r"(?![\w])", re.IGNORECASE) if name else None
    texts = [t for t in answer_texts if t and len(t) >= 6]

    def s(x: Any) -> Any:
        if isinstance(x, str):
            for t in texts:
                x = x.replace(t, "[deleted]")
            return rx.sub(PLACEHOLDER_NAME, x) if rx else x
        if isinstance(x, list):
            return [s(i) for i in x if not (isinstance(i, dict) and i.get("member_id") == member_id and ("answer" in i or "traits" in i or "notes" in i))]
        if isinstance(x, dict):
            return {k: s(v) for k, v in x.items() if k != str(member_id) or not isinstance(v, list)}
        return x

    return s(obj)


def _scrub_panel(data: dict[str, Any], member_id: int, name: str) -> dict[str, Any]:
    d = _scrub(data, name, member_id, [])
    for c in d.get("characters", []):
        if c.get("member_id") == member_id:
            c["placeholder"] = True  # rendered as a neutral silhouette (membership is 'deleted')
    return d


def delete_member_data(db: Session, m: Membership) -> None:
    name = m.display_name
    store = get_storage()
    answers = list(db.scalars(select(Answer).where(Answer.membership_id == m.id)))
    answer_texts = [a.text for a in answers] + [a.photo_caption for a in answers]
    for a in answers:
        if a.photo_key:
            try:
                store.delete(a.photo_key)
            except Exception:  # noqa: BLE001 - keep going; row still removed
                pass
    answer_ids = [a.id for a in answers]
    db.execute(delete(Answer).where(Answer.membership_id == m.id))
    db.execute(delete(Comment).where(Comment.membership_id == m.id))
    db.execute(delete(Reaction).where(Reaction.membership_id == m.id))
    db.execute(delete(Ballot).where(Ballot.membership_id == m.id))
    db.execute(update(Veto).where(Veto.membership_id == m.id).values(membership_id=None, reason=""))
    db.execute(update(Share).where(Share.membership_id == m.id).values(membership_id=None))
    db.execute(update(Event).where(Event.membership_id == m.id).values(membership_id=None, data={}))

    # past episodes: placeholder + scrub name, answers and inputs
    for ep in db.scalars(select(Episode).where(Episode.group_id == m.group_id)):
        for p in ep.panels:
            if m.id in p.member_ids() or (name and name.lower() in str(p.data).lower()) or p.data.get("photo_answer_id") in answer_ids:
                d = _scrub_panel(p.data, m.id, name)
                if d.get("photo_answer_id") in answer_ids:
                    d["photo_answer_id"] = None
                    d.pop("photo_caption", None)
                p.data = d
        ep.inputs = _scrub(ep.inputs or {}, name, m.id, answer_texts)
        ep.plan = _scrub(ep.plan or {}, name, m.id, answer_texts)
        ep.safety = _scrub(ep.safety or {}, name, m.id, answer_texts)
        ep.title = _scrub(ep.title, name, m.id, [])
        ep.cliffhanger = _scrub(ep.cliffhanger, name, m.id, [])
        # raw LLM logs contain their answers: keep tokens/cost, drop the text
        db.execute(update(LLMCall).where(LLMCall.episode_id == ep.id).values(prompt_text="[scrubbed: member data deleted]", response_text="[scrubbed]"))

    # memory: every version, so a rollback can't resurrect it
    for row in db.scalars(select(GroupMemory).where(GroupMemory.group_id == m.group_id)):
        data = dict(row.data or {})
        notes = dict(data.get("character_notes", {}))
        notes.pop(str(m.id), None)
        data["character_notes"] = notes
        gags = []
        for g in data.get("running_gags", []):
            g = dict(g)
            g["member_ids"] = [x for x in g.get("member_ids", []) if x != m.id]
            gags.append(g)
        data["running_gags"] = gags
        row.data = _scrub(data, name, m.id, answer_texts)

    m.status = "deleted"
    m.display_name = "Former member"
    m.avatar, m.traits, m.custom_trait = {}, [], ""
    m.off_limits, m.off_limits_text = [], ""
    m.share_allowed = False
    m.character_done = False
    m.left_at = m.left_at or utcnow()
    db.flush()


def delete_user_data(db: Session, user: User) -> None:
    """Delete everything for this person in every group they belong to."""
    for m in list(user.memberships):
        if m.status != "deleted":
            delete_member_data(db, m)
    user.deleted_at = utcnow()
    user.token = new_token()  # invalidates their personal link and cookie
    db.commit()
