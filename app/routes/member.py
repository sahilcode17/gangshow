from __future__ import annotations

from collections import Counter

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..events import track
from ..models import Answer, Ballot, Comment, DailyPrompt, Episode, Event, Membership, Panel, Reaction, Share
from ..security import GroupAccess, csrf_protect, get_user, group_access, rate_limit
from ..services import memory as memory_svc
from ..services.episodes import (
    REACTION_EMOJI, can_share, cast_for_title, members_map, my_reactions, panel_views, reaction_counts, veto_panel,
)
from ..services.privacy import delete_user_data, leave_group
from ..services.prompts import ensure_daily_prompt
from ..services.season import season_day
from ..services.votes import open_vote, tally
from ..storage import PhotoError, get_storage, save_photo
from ..timeutil import prompt_is_open, prompt_window, today_ist, utcnow
from ..web import render
from .forms import FormError, apply_character, parse_character

router = APIRouter(prefix="/g/{group_id}", dependencies=[Depends(csrf_protect)])


def _mid(acc: GroupAccess) -> int | None:
    return acc.member.id if acc.member else None


def _require_member(acc: GroupAccess) -> Membership:
    if acc.member is None:
        raise HTTPException(403, "Admins preview this page; only members can do that.")
    return acc.member


def _answer_status(db: Session, group_id: int, dp: DailyPrompt):
    cast = list(db.scalars(select(Membership).where(Membership.group_id == group_id, Membership.status == "active",
                                                    Membership.character_done.is_(True)).order_by(Membership.display_name)))
    answered = set(db.scalars(select(Answer.membership_id).where(Answer.daily_prompt_id == dp.id)))
    return [(m.display_name, m.id in answered) for m in cast]


@router.get("")
def group_home(group_id: int, request: Request, acc: GroupAccess = Depends(group_access), db: Session = Depends(get_db)):
    g = acc.group
    today = today_ist()
    dp = ensure_daily_prompt(db, g, today)
    mine = None
    if acc.member:
        mine = db.scalar(select(Answer).where(Answer.daily_prompt_id == dp.id, Answer.membership_id == acc.member.id))
    episodes = list(db.scalars(select(Episode).where(Episode.group_id == g.id, Episode.status == "published").order_by(Episode.date.desc())))
    vote = open_vote(db, g.id)
    voted = None
    if vote and acc.member:
        voted = db.scalar(select(Ballot.option_idx).where(Ballot.vote_id == vote.id, Ballot.membership_id == acc.member.id))
    open_now = prompt_is_open(today)
    start, end = prompt_window(today)
    counts = tally(db, vote) if vote is not None and voted is not None else None
    return render(request, "member/home.html", acc=acc, group=g, dp=dp, mine=mine, episodes=episodes, vote=vote, voted=voted, counts=counts,
                  open_now=open_now, opens=start, closes=end, status=_answer_status(db, g.id, dp),
                  welcome=request.query_params.get("welcome"), season_day=season_day(g, today) if g.season_start_date else None,
                  link=f"{settings.base_url}/m/{acc.member.user.token}" if acc.member else None)


# ---------------------------------------------------------------- evening prompt
@router.get("/today")
def today_page(group_id: int, request: Request, acc: GroupAccess = Depends(group_access), db: Session = Depends(get_db)):
    today = today_ist()
    dp = ensure_daily_prompt(db, acc.group, today)
    mine = None
    if acc.member:
        mine = db.scalar(select(Answer).where(Answer.daily_prompt_id == dp.id, Answer.membership_id == acc.member.id))
        track(db, "prompt_viewed", acc.member.id, acc.group.id, prompt_id=dp.prompt_id, date=today.isoformat())
        db.commit()
    start, end = prompt_window(today)
    return render(request, "member/today.html", acc=acc, group=acc.group, dp=dp, mine=mine, open_now=prompt_is_open(today),
                  opens=start, closes=end, status=_answer_status(db, acc.group.id, dp), error=None, saved=request.query_params.get("saved"))


@router.post("/answer")
async def submit_answer(group_id: int, request: Request, acc: GroupAccess = Depends(group_access), db: Session = Depends(get_db)):
    m = _require_member(acc)
    rate_limit(request, f"answer:{m.id}", limit=20, window_s=60)
    today = today_ist()
    dp = ensure_daily_prompt(db, acc.group, today)
    start, end = prompt_window(today)

    def fail(msg: str, code: int = 400):
        mine = db.scalar(select(Answer).where(Answer.daily_prompt_id == dp.id, Answer.membership_id == m.id))
        return render(request, "member/today.html", acc=acc, group=acc.group, dp=dp, mine=mine, open_now=prompt_is_open(today),
                      opens=start, closes=end, status=_answer_status(db, acc.group.id, dp), error=msg, saved=None, status_code=code)

    if not prompt_is_open(today):
        return fail("Answers are closed right now. Prompts open at 5:00 PM and close at 11:30 PM.", 403)
    form = await request.form()
    text = str(form.get("text", "")).strip()
    if len(text) > 280:
        return fail("Keep it to 280 characters.")
    caption = str(form.get("photo_caption", "")).strip()[:140]
    upload = form.get("photo")
    a = db.scalar(select(Answer).where(Answer.daily_prompt_id == dp.id, Answer.membership_id == m.id))
    new_key = None
    if isinstance(upload, UploadFile) or hasattr(upload, "read"):
        raw = await upload.read()
        if raw:
            try:
                new_key = save_photo(acc.group.id, raw)
            except PhotoError as e:
                return fail(str(e))
    if not text and not new_key and not (a and a.photo_key and form.get("remove_photo") != "on"):
        return fail("Write something (or add a photo) first.")
    if a is None:
        a = Answer(daily_prompt_id=dp.id, membership_id=m.id)
        db.add(a)
    a.text = text
    a.photo_caption = caption
    if new_key or form.get("remove_photo") == "on":
        if a.photo_key:
            get_storage().delete(a.photo_key)
        a.photo_key = new_key
    a.updated_at = utcnow()
    db.flush()
    track(db, "answer_submitted", m.id, acc.group.id, answer_id=a.id, has_photo=bool(a.photo_key), length=len(text))
    db.commit()
    return RedirectResponse(f"/g/{group_id}/today?saved=1", status_code=303)


# ---------------------------------------------------------------- episodes
def _episode(db: Session, acc: GroupAccess, episode_id: int) -> Episode:
    ep = db.get(Episode, episode_id)
    if ep is None or ep.group_id != acc.group.id:
        raise HTTPException(404)
    if ep.status != "published" and not acc.admin:
        raise HTTPException(404, "This episode isn't out yet.")
    return ep


def _episode_ctx(db: Session, acc: GroupAccess, ep: Episode):
    return dict(
        acc=acc, group=acc.group, ep=ep, views=panel_views(db, ep), counts=reaction_counts(db, ep),
        mine=my_reactions(db, ep, _mid(acc)), cast=cast_for_title(db, ep),
        comments=list(db.scalars(select(Comment).where(Comment.episode_id == ep.id).order_by(Comment.created_at))),
    )


@router.get("/e/{episode_id}")
def read_episode(group_id: int, episode_id: int, request: Request, acc: GroupAccess = Depends(group_access), db: Session = Depends(get_db)):
    ep = _episode(db, acc, episode_id)
    if acc.member:
        track(db, "episode_opened", acc.member.id, acc.group.id, ep.id, read_seconds=0)
        db.commit()
    nxt = db.scalar(select(Episode).where(Episode.group_id == ep.group_id, Episode.status == "published", Episode.date > ep.date).order_by(Episode.date))
    return render(request, "member/episode.html", next_ep=nxt, **_episode_ctx(db, acc, ep))


@router.post("/e/{episode_id}/react")
async def react(group_id: int, episode_id: int, request: Request, acc: GroupAccess = Depends(group_access), db: Session = Depends(get_db)):
    m = _require_member(acc)
    ep = _episode(db, acc, episode_id)
    form = await request.form()
    emoji = str(form.get("emoji", ""))
    if emoji not in REACTION_EMOJI:
        raise HTTPException(400, "Unknown reaction")
    pid = form.get("panel_id")
    panel_id = int(pid) if pid else None
    if panel_id is not None and not db.scalar(select(Panel.id).where(Panel.id == panel_id, Panel.episode_id == ep.id)):
        raise HTTPException(404)
    r = db.scalar(select(Reaction).where(Reaction.episode_id == ep.id, Reaction.panel_id.is_(None) if panel_id is None else Reaction.panel_id == panel_id,
                                         Reaction.membership_id == m.id, Reaction.emoji == emoji))
    if r:
        db.delete(r)
    else:
        db.add(Reaction(episode_id=ep.id, panel_id=panel_id, membership_id=m.id, emoji=emoji))
        track(db, "reaction_added", m.id, acc.group.id, ep.id, panel_id=panel_id, emoji=emoji)
    db.commit()
    return render(request, "partials/reactions.html", ep=ep, panel_id=panel_id, counts=reaction_counts(db, ep), mine=my_reactions(db, ep, m.id), acc=acc, group=acc.group)


@router.post("/e/{episode_id}/comment")
async def comment(group_id: int, episode_id: int, request: Request, acc: GroupAccess = Depends(group_access), db: Session = Depends(get_db)):
    m = _require_member(acc)
    rate_limit(request, f"comment:{m.id}", limit=15, window_s=60)
    ep = _episode(db, acc, episode_id)
    form = await request.form()
    text = " ".join(str(form.get("text", "")).split())
    if not text:
        raise HTTPException(400, "Write something first.")
    if len(text) > 300:
        raise HTTPException(400, "Comments are max 300 characters.")
    c = Comment(episode_id=ep.id, membership_id=m.id, text=text)
    db.add(c)
    db.flush()
    track(db, "comment_added", m.id, acc.group.id, ep.id, comment_id=c.id)
    db.commit()
    comments = list(db.scalars(select(Comment).where(Comment.episode_id == ep.id).order_by(Comment.created_at)))
    return render(request, "partials/comments.html", comments=comments, ep=ep, acc=acc, group=acc.group)


@router.post("/e/{episode_id}/finished")
def finished(group_id: int, episode_id: int, acc: GroupAccess = Depends(group_access), db: Session = Depends(get_db)):
    if acc.member:
        ep = _episode(db, acc, episode_id)
        exists = db.scalar(select(Event.id).where(Event.name == "episode_finished", Event.episode_id == ep.id, Event.membership_id == acc.member.id))
        if not exists:
            track(db, "episode_finished", acc.member.id, acc.group.id, ep.id)
            db.commit()
    return Response(status_code=204)


@router.post("/e/{episode_id}/readtime")
async def readtime(group_id: int, episode_id: int, request: Request, acc: GroupAccess = Depends(group_access), db: Session = Depends(get_db)):
    if acc.member:
        form = await request.form()
        try:
            secs = max(0.0, min(float(form.get("seconds", 0)), 3600.0))
        except ValueError:
            secs = 0.0
        ev = db.scalar(select(Event).where(Event.name == "episode_opened", Event.episode_id == episode_id,
                                           Event.membership_id == acc.member.id).order_by(Event.id.desc()))
        if ev:
            ev.data = dict(ev.data or {}, read_seconds=max(secs, float((ev.data or {}).get("read_seconds", 0))))
            db.commit()
    return Response(status_code=204)


@router.post("/p/{panel_id}/veto")
async def veto(group_id: int, panel_id: int, request: Request, acc: GroupAccess = Depends(group_access), db: Session = Depends(get_db)):
    m = _require_member(acc)
    p = db.get(Panel, panel_id)
    if p is None or p.episode.group_id != acc.group.id:
        raise HTTPException(404)
    form = await request.form()
    reason = str(form.get("reason", "")).strip()[:300]
    try:
        veto_panel(db, p, m, reason)
    except PermissionError as e:
        raise HTTPException(403, str(e))
    track(db, "panel_vetoed", m.id, acc.group.id, p.episode_id, panel_id=p.id, reason=reason)
    db.commit()
    return HTMLResponse('<div class="panel-hidden">Panel taken down. Thanks for telling us — the showrunner has been alerted and will fix or remove it.</div>')


@router.post("/p/{panel_id}/share")
def share(group_id: int, panel_id: int, acc: GroupAccess = Depends(group_access), db: Session = Depends(get_db)):
    m = _require_member(acc)
    p = db.get(Panel, panel_id)
    if p is None or p.episode.group_id != acc.group.id:
        raise HTTPException(404)
    if not can_share(p, members_map(db, acc.group.id)):
        raise HTTPException(403, "Everyone in this panel needs to allow sharing first.")
    db.add(Share(panel_id=p.id, episode_id=p.episode_id, group_id=acc.group.id, membership_id=m.id))
    track(db, "panel_shared", m.id, acc.group.id, p.episode_id, panel_id=p.id)
    db.commit()
    return JSONResponse({"ok": True})


# ---------------------------------------------------------------- Sunday vote
@router.post("/vote")
async def cast_vote(group_id: int, request: Request, acc: GroupAccess = Depends(group_access), db: Session = Depends(get_db)):
    m = _require_member(acc)
    v = open_vote(db, acc.group.id)
    if v is None:
        raise HTTPException(400, "There's no vote open right now.")
    form = await request.form()
    try:
        idx = int(form.get("option", -1))
    except ValueError:
        idx = -1
    if not 0 <= idx < len(v.options):
        raise HTTPException(400, "Pick one of the options.")
    b = db.scalar(select(Ballot).where(Ballot.vote_id == v.id, Ballot.membership_id == m.id))
    if b is None:
        db.add(Ballot(vote_id=v.id, membership_id=m.id, option_idx=idx))
    else:
        b.option_idx = idx
    track(db, "vote_cast", m.id, acc.group.id, v.episode_id, vote_id=v.id, option=idx)
    db.commit()
    return render(request, "partials/vote.html", vote=v, voted=idx, counts=tally(db, v), acc=acc, group=acc.group)


# ---------------------------------------------------------------- recap + wrapped
@router.get("/recap")
def recap(group_id: int, request: Request, acc: GroupAccess = Depends(group_access), db: Session = Depends(get_db)):
    g = acc.group
    mem = memory_svc.current_data(db, g.id)
    published = {e.id: e for e in db.scalars(select(Episode).where(Episode.group_id == g.id, Episode.status == "published"))}
    items = [e for e in mem.get("episodes", []) if e.get("season") == g.season_number and e.get("episode_id") in published]
    gags = [x for x in mem.get("running_gags", []) if x.get("active", True)]
    return render(request, "member/recap.html", acc=acc, group=g, items=items, gags=gags, arc=mem.get("season_arc", {}))


@router.get("/wrapped/{season}")
def wrapped(group_id: int, season: int, request: Request, acc: GroupAccess = Depends(group_access), db: Session = Depends(get_db)):
    g = acc.group
    eps = list(db.scalars(select(Episode).where(Episode.group_id == g.id, Episode.season_number == season, Episode.status == "published").order_by(Episode.date)))
    if not eps:
        raise HTTPException(404, "Nothing to wrap yet.")
    ep_ids = [e.id for e in eps]
    counts = Counter(dict(db.execute(
        select(Reaction.panel_id, func.count()).where(Reaction.episode_id.in_(ep_ids), Reaction.panel_id.isnot(None)).group_by(Reaction.panel_id)
    ).all()))
    members = members_map(db, g.id)
    top = []
    for pid, n in counts.most_common(15):
        p = db.get(Panel, pid)
        if p and p.visible:
            from ..comic import build_panel_view
            from ..services.episodes import photo_url

            v = build_panel_view(p.data, members, photo_url)
            v.update(id=p.id, reactions=n, ep=p.episode)
            top.append(v)
        if len(top) == 5:
            break
    mem = memory_svc.current_data(db, g.id)
    gag_by_member = {}
    for mid, info in members.items():
        if info.deleted:
            continue
        mine = [x for x in mem.get("running_gags", []) if mid in x.get("member_ids", [])]
        if mine:
            gag_by_member[info.name] = max(mine, key=lambda x: x.get("times_used", 0))
    finished = eps[-1].is_finale or (season < g.season_number)
    return render(request, "member/wrapped.html", acc=acc, group=g, season=season, eps=eps, top=top, gag_by_member=gag_by_member, finished=finished)


# ---------------------------------------------------------------- settings
@router.get("/settings")
def settings_page(group_id: int, request: Request, acc: GroupAccess = Depends(group_access)):
    m = _require_member(acc)
    return render(request, "member/settings.html", acc=acc, group=acc.group, m=m, error=None, saved=request.query_params.get("saved"),
                  link=f"{settings.base_url}/m/{m.user.token}")


@router.post("/settings")
async def settings_save(group_id: int, request: Request, acc: GroupAccess = Depends(group_access), db: Session = Depends(get_db)):
    m = _require_member(acc)
    form = await request.form()
    try:
        data = parse_character(form)
    except FormError as e:
        return render(request, "member/settings.html", acc=acc, group=acc.group, m=m, error=str(e), saved=None, status_code=400,
                      link=f"{settings.base_url}/m/{m.user.token}")
    changed = [k for k, v in data.items() if getattr(m, k) != v]
    apply_character(m, data)
    track(db, "settings_changed", m.id, acc.group.id, fields=changed)
    db.commit()
    return RedirectResponse(f"/g/{group_id}/settings?saved=1", status_code=303)


@router.post("/leave")
async def leave(group_id: int, request: Request, acc: GroupAccess = Depends(group_access), db: Session = Depends(get_db)):
    m = _require_member(acc)
    form = await request.form()
    if form.get("confirm") != "on":
        raise HTTPException(400, "Tick the box to confirm.")
    leave_group(db, m)
    return render(request, "member/bye.html", deleted=False, group=acc.group)


@router.post("/delete-my-data")
async def delete_my_data(group_id: int, request: Request, acc: GroupAccess = Depends(group_access), db: Session = Depends(get_db)):
    m = _require_member(acc)
    form = await request.form()
    if str(form.get("confirm_text", "")).strip().upper() != "DELETE":
        raise HTTPException(400, "Type DELETE to confirm.")
    delete_user_data(db, m.user)
    resp = render(request, "member/bye.html", deleted=True, group=acc.group)
    resp.delete_cookie("gs_user")
    return resp
