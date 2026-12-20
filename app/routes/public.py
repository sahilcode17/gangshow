from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..avatar import normalize_avatar, random_avatar, render_avatar_svg
from ..config import settings
from ..db import get_db
from ..models import Answer, Group, Membership, User
from ..security import (
    MEMBER_COOKIE, MEMBER_MAX_AGE, csrf_protect, current_user, get_user, is_admin, member_cookie_value,
    membership_for, rate_limit,
)
from ..storage import get_storage
from ..timeutil import utcnow
from ..events import track
from ..web import render
from .forms import FormError, apply_character, parse_character

router = APIRouter(dependencies=[Depends(csrf_protect)])


def _set_member_cookie(resp: Response, user: User) -> None:
    resp.set_cookie(MEMBER_COOKIE, member_cookie_value(user), max_age=MEMBER_MAX_AGE, httponly=True,
                    samesite="lax", secure=settings.cookie_secure)


@router.get("/")
def home(request: Request, db: Session = Depends(get_db)):
    if current_user(request, db):
        return RedirectResponse("/me", status_code=303)
    if is_admin(request):
        return RedirectResponse("/admin", status_code=303)
    return render(request, "landing.html")


@router.get("/m/{token}")
def personal_link(token: str, request: Request, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.token == token, User.deleted_at.is_(None)))
    if user is None:
        raise HTTPException(404, "This personal link isn't valid any more. Ask the admin for a fresh one.")
    resp = RedirectResponse("/me", status_code=303)
    _set_member_cookie(resp, user)
    return resp


@router.get("/me")
def me(request: Request, user: User = Depends(get_user), db: Session = Depends(get_db)):
    ms = [m for m in user.memberships if m.status in ("active", "pending")]
    if len(ms) == 1 and ms[0].status == "active" and ms[0].character_done and not request.query_params.get("stay"):
        return RedirectResponse(f"/g/{ms[0].group_id}", status_code=303)
    return render(request, "member/me.html", user=user, memberships=ms, link=f"{settings.base_url}/m/{user.token}")


# ---------------------------------------------------------------- join flow
def _group_for_invite(db: Session, token: str) -> Group:
    g = db.scalar(select(Group).where(Group.invite_token == token))
    if g is None:
        raise HTTPException(404, "This invite link doesn't exist.")
    return g


def _member_count(db: Session, g: Group) -> int:
    return db.scalar(
        select(func.count()).select_from(Membership).where(Membership.group_id == g.id, Membership.status.in_(["active", "pending"]))
    ) or 0


@router.get("/join/{token}")
def join_form(token: str, request: Request, db: Session = Depends(get_db)):
    g = _group_for_invite(db, token)
    user = current_user(request, db)
    existing = membership_for(db, user, g.id, statuses=("active", "pending"))
    if existing:
        return RedirectResponse(f"/g/{g.id}", status_code=303)
    closed = (not g.joining_open) or _member_count(db, g) >= settings.max_group_size
    return render(request, "member/join.html", group=g, closed=closed, error=None, name="")


@router.post("/join/{token}")
async def join_submit(token: str, request: Request, db: Session = Depends(get_db)):
    rate_limit(request, "join", limit=10, window_s=60)
    g = _group_for_invite(db, token)
    form = await request.form()
    name = " ".join(str(form.get("display_name", "")).split())[:40]
    if not g.joining_open or _member_count(db, g) >= settings.max_group_size:
        return render(request, "member/join.html", group=g, closed=True, error=None, name=name)
    if form.get("age_ok") != "on":
        return render(request, "member/join.html", group=g, closed=False, name=name, status_code=400,
                      error="GangShow is for adults only. You need to be 18 or older to join.")
    if len(name) < 2:
        return render(request, "member/join.html", group=g, closed=False, name=name, status_code=400,
                      error="Pick a display name (at least 2 characters).")
    taken = db.scalar(select(Membership.id).where(
        Membership.group_id == g.id, func.lower(Membership.display_name) == name.lower(), Membership.status.in_(["active", "pending"])))
    if taken:
        return render(request, "member/join.html", group=g, closed=False, name=name, status_code=400,
                      error="Someone in this group already uses that name. Try a variation.")
    user = current_user(request, db)
    if user is None:
        user = User()
        db.add(user)
        db.flush()
    m = db.scalar(select(Membership).where(Membership.user_id == user.id, Membership.group_id == g.id))
    if m is None:
        m = Membership(user_id=user.id, group_id=g.id, display_name=name)
        db.add(m)
    m.display_name, m.status, m.age_confirmed = name, "pending", True
    m.avatar = m.avatar or random_avatar(f"{user.id}:{name}")
    db.commit()
    resp = RedirectResponse(f"/g/{g.id}/consent", status_code=303)
    _set_member_cookie(resp, user)
    return resp


def _pending_membership(db: Session, user: User, group_id: int) -> Membership:
    m = membership_for(db, user, group_id, statuses=("pending", "active"))
    if m is None:
        raise HTTPException(404, "You haven't joined this group.")
    return m


@router.get("/g/{group_id}/consent")
def consent_form(group_id: int, request: Request, user: User = Depends(get_user), db: Session = Depends(get_db)):
    m = _pending_membership(db, user, group_id)
    return render(request, "member/consent.html", m=m, group=m.group, error=None)


@router.post("/g/{group_id}/consent")
async def consent_submit(group_id: int, request: Request, user: User = Depends(get_user), db: Session = Depends(get_db)):
    m = _pending_membership(db, user, group_id)
    form = await request.form()
    if form.get("agree") != "on":
        return render(request, "member/consent.html", m=m, group=m.group, status_code=400,
                      error="You need to agree to continue. You can always leave or delete your data later.")
    m.consent_at = utcnow()
    db.commit()
    return RedirectResponse(f"/g/{group_id}/character", status_code=303)


@router.get("/g/{group_id}/character")
def character_form(group_id: int, request: Request, user: User = Depends(get_user), db: Session = Depends(get_db)):
    m = _pending_membership(db, user, group_id)
    if m.consent_at is None:
        return RedirectResponse(f"/g/{group_id}/consent", status_code=303)
    return render(request, "member/character.html", m=m, group=m.group, error=None, setup=True)


@router.post("/g/{group_id}/character")
async def character_submit(group_id: int, request: Request, user: User = Depends(get_user), db: Session = Depends(get_db)):
    m = _pending_membership(db, user, group_id)
    form = await request.form()
    try:
        data = parse_character(form)
    except FormError as e:
        return render(request, "member/character.html", m=m, group=m.group, error=str(e), setup=True, status_code=400)
    first_time = not m.character_done
    apply_character(m, data)
    m.character_done = True
    m.status = "active"
    db.commit()
    return RedirectResponse(f"/g/{group_id}?welcome=1" if first_time else f"/g/{group_id}", status_code=303)


@router.post("/avatar/preview")
async def avatar_preview(request: Request):
    form = await request.form()
    av = normalize_avatar({k: form.get(k) for k in ("skin", "hair_style", "hair_colour", "accessory", "outfit")})
    expr = str(form.get("expression") or "happy")
    return Response(str(render_avatar_svg(av, expr, "standing")), media_type="text/html")


# ---------------------------------------------------------------- photos (private)
@router.get("/photo/{answer_id}")
def photo(answer_id: int, request: Request, db: Session = Depends(get_db)):
    a = db.get(Answer, answer_id)
    if a is None or not a.photo_key:
        raise HTTPException(404)
    gid = a.daily_prompt.group_id
    if not is_admin(request):
        user = current_user(request, db)
        if membership_for(db, user, gid) is None:
            raise HTTPException(403, "Photos are only visible to members of this group.")
    data = get_storage().get(a.photo_key)
    if data is None:
        raise HTTPException(404)
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})
