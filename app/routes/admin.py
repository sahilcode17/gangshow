from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..avatar import ACCESSORIES, EXPRESSIONS, HAIR_COLOURS, HAIR_STYLES, OUTFIT_COLOURS, POSES, SKIN_TONES
from ..config import settings
from ..db import get_db
from ..models import (
    AdminAlert, Episode, Group, LLMCall, Membership, Panel, Prompt, SundayVote, Veto, new_token,
)
from ..security import (
    ADMIN_COOKIE, ADMIN_MAX_AGE, admin_cookie_value, check_admin_password, csrf_protect, rate_limit, require_admin,
)
from ..services import memory as memory_svc
from ..services import metrics as metrics_svc
from ..services.episodes import approve, members_map, panel_views
from ..services.prompts import ensure_daily_prompt, load_bank
from ..services.season import season_day
from ..services.votes import tally
from ..timeutil import today_ist, utcnow
from ..web import render

router = APIRouter(prefix="/admin", dependencies=[Depends(csrf_protect)])
auth = [Depends(require_admin)]


def back(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


# ---------------------------------------------------------------- login
@router.get("/login")
def login_form(request: Request):
    return render(request, "admin/login.html", error=None, next=request.query_params.get("next", "/admin"))


@router.post("/login")
async def login(request: Request):
    rate_limit(request, "admin_login", limit=8, window_s=300)
    form = await request.form()
    nxt = str(form.get("next") or "/admin")
    if not nxt.startswith("/admin"):
        nxt = "/admin"
    if not check_admin_password(str(form.get("email", "")), str(form.get("password", ""))):
        return render(request, "admin/login.html", error="Wrong email or password.", next=nxt, status_code=401)
    resp = back(nxt)
    resp.set_cookie(ADMIN_COOKIE, admin_cookie_value(), max_age=ADMIN_MAX_AGE, httponly=True, samesite="lax", secure=settings.cookie_secure)
    return resp


@router.post("/logout")
def logout():
    resp = back("/admin/login")
    resp.delete_cookie(ADMIN_COOKIE)
    return resp


# ---------------------------------------------------------------- dashboard
def _counts(db: Session) -> dict:
    return {
        "queue": db.scalar(select(func.count()).select_from(Episode).where(Episode.status.in_(["draft", "needs_review", "failed"]))) or 0,
        "alerts": db.scalar(select(func.count()).select_from(AdminAlert).where(AdminAlert.seen.is_(False))) or 0,
        "vetoes": db.scalar(select(func.count()).select_from(Veto).where(Veto.resolution == "open")) or 0,
    }


@router.get("", dependencies=auth)
def dashboard(request: Request, db: Session = Depends(get_db)):
    rows = []
    yday = today_ist() - timedelta(days=1)
    for g in db.scalars(select(Group).order_by(Group.id)):
        members = db.scalar(select(func.count()).select_from(Membership).where(Membership.group_id == g.id, Membership.status == "active")) or 0
        ep = db.scalar(select(Episode).where(Episode.group_id == g.id, Episode.date == yday))
        rows.append({"g": g, "members": members, "day": season_day(g, today_ist()) if g.season_start_date else None, "ep": ep})
    return render(request, "admin/dashboard.html", rows=rows, counts=_counts(db), yday=yday)


# ---------------------------------------------------------------- groups
@router.post("/groups", dependencies=auth)
async def create_group(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    name = str(form.get("name", "")).strip()[:80]
    if not name:
        raise HTTPException(400, "Group needs a name")
    g = Group(name=name, language="hinglish" if form.get("language") == "hinglish" else "english",
              season_length_days=settings.season_length_days)
    db.add(g)
    db.commit()
    return back(f"/admin/groups/{g.id}")


def _whatsapp(db: Session, g: Group) -> dict[str, str]:
    base = settings.base_url
    latest = db.scalar(select(Episode).where(Episode.group_id == g.id, Episode.status == "published").order_by(Episode.date.desc()))
    morning = (f"📺 {g.name} — Episode {latest.number}: “{latest.title}” is out 👀\n{base}/g/{g.id}/e/{latest.id}"
               if latest else f"No episode published yet for {g.name}.")
    dp = ensure_daily_prompt(db, g, today_ist())
    evening = (f"🎬 Tonight's GangShow prompt: “{dp.prompt.text}”\n"
               f"Answer before 11:30 PM (a photo is fine too) 👉 {base}/g/{g.id}/today")
    return {"morning": morning, "evening": evening}


@router.get("/groups/{group_id}", dependencies=auth)
def group_detail(group_id: int, request: Request, db: Session = Depends(get_db)):
    g = db.get(Group, group_id)
    if g is None:
        raise HTTPException(404)
    members = list(db.scalars(select(Membership).where(Membership.group_id == g.id).order_by(Membership.joined_at)))
    eps = list(db.scalars(select(Episode).where(Episode.group_id == g.id).order_by(Episode.date.desc()).limit(60)))
    costs = {e.id: metrics_svc.episode_cost(db, e.id) for e in eps}
    votes = list(db.scalars(select(SundayVote).where(SundayVote.group_id == g.id).order_by(SundayVote.vote_date.desc()).limit(5)))
    return render(request, "admin/group.html", g=g, members=members, eps=eps, costs=costs, wa=_whatsapp(db, g),
                  invite=f"{settings.base_url}/join/{g.invite_token}", base=settings.base_url, counts=_counts(db),
                  votes=[(v, tally(db, v)) for v in votes], yday=today_ist() - timedelta(days=1),
                  day=season_day(g, today_ist()) if g.season_start_date else None)


@router.post("/groups/{group_id}/edit", dependencies=auth)
async def edit_group(group_id: int, request: Request, db: Session = Depends(get_db)):
    g = db.get(Group, group_id)
    form = await request.form()
    g.name = str(form.get("name", g.name)).strip()[:80] or g.name
    g.language = "hinglish" if form.get("language") == "hinglish" else "english"
    g.joining_open = form.get("joining_open") == "on"
    g.status = "paused" if form.get("paused") == "on" else "active"
    try:
        g.season_length_days = max(7, min(int(form.get("season_length_days", g.season_length_days)), 120))
    except ValueError:
        pass
    db.commit()
    return back(f"/admin/groups/{group_id}")


@router.post("/groups/{group_id}/invite", dependencies=auth)
def regen_invite(group_id: int, db: Session = Depends(get_db)):
    g = db.get(Group, group_id)
    g.invite_token = new_token()
    db.commit()
    return back(f"/admin/groups/{group_id}")


@router.post("/groups/{group_id}/generate", dependencies=auth)
async def generate_now(group_id: int, request: Request, db: Session = Depends(get_db)):
    from ..llm.pipeline import generate_episode
    from ..scheduler import run_in_background

    form = await request.form()
    try:
        d = date.fromisoformat(str(form.get("date")))
    except ValueError:
        d = today_ist() - timedelta(days=1)
    ep = db.scalar(select(Episode).where(Episode.group_id == group_id, Episode.date == d))
    if ep and ep.status in ("approved", "published"):
        raise HTTPException(400, "That episode is already approved/published.")
    run_in_background(generate_episode, group_id, d, str(form.get("note", "")).strip())
    return back(f"/admin/groups/{group_id}?generating={d}")


@router.post("/members/{member_id}/regen-link", dependencies=auth)
def regen_link(member_id: int, db: Session = Depends(get_db)):
    m = db.get(Membership, member_id)
    m.user.token = new_token()
    db.commit()
    return back(f"/admin/groups/{m.group_id}#members")


@router.post("/members/{member_id}/remove", dependencies=auth)
def remove_member(member_id: int, db: Session = Depends(get_db)):
    m = db.get(Membership, member_id)
    if m.status in ("active", "pending"):
        m.status = "removed"
        m.left_at = utcnow()
        db.commit()
    return back(f"/admin/groups/{m.group_id}#members")


# ---------------------------------------------------------------- memory
@router.get("/groups/{group_id}/memory", dependencies=auth)
def memory_page(group_id: int, request: Request, db: Session = Depends(get_db)):
    g = db.get(Group, group_id)
    return render(request, "admin/memory.html", g=g, versions=memory_svc.history(db, group_id), counts=_counts(db))


@router.post("/groups/{group_id}/memory/rollback", dependencies=auth)
async def memory_rollback(group_id: int, request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    memory_svc.rollback(db, group_id, int(form.get("version")))
    db.commit()
    return back(f"/admin/groups/{group_id}/memory")


# ---------------------------------------------------------------- review queue
@router.get("/review", dependencies=auth)
def review_queue(request: Request, db: Session = Depends(get_db)):
    eps = list(db.scalars(select(Episode).where(Episode.status.in_(["generating", "draft", "needs_review", "failed", "approved"])).order_by(Episode.date.desc())))
    vetoes = list(db.scalars(select(Veto).where(Veto.resolution == "open").order_by(Veto.created_at.desc())))
    costs = {e.id: metrics_svc.episode_cost(db, e.id) for e in eps}
    return render(request, "admin/review.html", eps=eps, vetoes=vetoes, costs=costs, counts=_counts(db))


@router.get("/episodes/{episode_id}", dependencies=auth)
def episode_review(episode_id: int, request: Request, db: Session = Depends(get_db)):
    ep = db.get(Episode, episode_id)
    if ep is None:
        raise HTTPException(404)
    calls = list(db.scalars(select(LLMCall).where(LLMCall.episode_id == ep.id).order_by(LLMCall.id)))
    vetoes = list(db.scalars(select(Veto).where(Veto.episode_id == ep.id)))
    names = {mid: info.name for mid, info in members_map(db, ep.group_id).items()}
    return render(request, "admin/episode.html", ep=ep, views=panel_views(db, ep, include_hidden=True), calls=calls,
                  cost=round(sum(c.cost_usd for c in calls), 4), vetoes=vetoes, names=names, counts=_counts(db),
                  flash=request.query_params.get("msg"))


def _ep(db: Session, episode_id: int) -> Episode:
    ep = db.get(Episode, episode_id)
    if ep is None:
        raise HTTPException(404)
    return ep


@router.post("/episodes/{episode_id}/approve", dependencies=auth)
def approve_episode(episode_id: int, db: Session = Depends(get_db)):
    from ..llm.pipeline import update_memory
    from ..scheduler import run_in_background

    ep = _ep(db, episode_id)
    if ep.status not in ("draft", "needs_review"):
        raise HTTPException(400, f"Can't approve an episode in status {ep.status}.")
    if not [p for p in ep.panels if p.visible]:
        raise HTTPException(400, "No visible panels left.")
    approve(db, ep)
    if not ep.memory_updated:
        run_in_background(lambda s, eid: update_memory(s, s.get(Episode, eid)), ep.id)
    return back(f"/admin/episodes/{episode_id}?msg=Approved")


@router.post("/episodes/{episode_id}/skip", dependencies=auth)
def skip_episode(episode_id: int, db: Session = Depends(get_db)):
    ep = _ep(db, episode_id)
    if ep.status == "published":
        raise HTTPException(400, "Already published.")
    ep.status = "skipped"
    db.commit()
    return back("/admin/review")


@router.post("/episodes/{episode_id}/unpublish", dependencies=auth)
def unpublish(episode_id: int, db: Session = Depends(get_db)):
    ep = _ep(db, episode_id)
    ep.status = "draft"
    db.commit()
    return back(f"/admin/episodes/{episode_id}?msg=Moved back to draft")


@router.post("/episodes/{episode_id}/regenerate", dependencies=auth)
async def regenerate_episode(episode_id: int, request: Request, db: Session = Depends(get_db)):
    from ..llm.pipeline import generate_episode
    from ..scheduler import run_in_background

    ep = _ep(db, episode_id)
    if ep.status in ("approved", "published"):
        raise HTTPException(400, "Unpublish it first.")
    form = await request.form()
    ep.status = "generating"
    db.commit()
    run_in_background(generate_episode, ep.group_id, ep.date, str(form.get("note", "")).strip()[:1000])
    return back(f"/admin/episodes/{episode_id}?msg=Regenerating... refresh in a minute or two")


@router.post("/episodes/{episode_id}/meta", dependencies=auth)
async def edit_meta(episode_id: int, request: Request, db: Session = Depends(get_db)):
    ep = _ep(db, episode_id)
    form = await request.form()
    ep.title = str(form.get("title", ep.title)).strip()[:120] or ep.title
    ep.cliffhanger = str(form.get("cliffhanger", ep.cliffhanger)).strip()[:300]
    db.commit()
    return back(f"/admin/episodes/{episode_id}?msg=Saved")


def _panel(db: Session, panel_id: int) -> Panel:
    p = db.get(Panel, panel_id)
    if p is None:
        raise HTTPException(404)
    return p


@router.post("/panels/{panel_id}/edit", dependencies=auth)
async def edit_panel(panel_id: int, request: Request, db: Session = Depends(get_db)):
    p = _panel(db, panel_id)
    form = await request.form()
    data = dict(p.data)
    bubbles = []
    for i, b in enumerate(data.get("bubbles", [])):
        txt = str(form.get(f"bubble_{i}", b.get("text", ""))).strip()[:90]
        if txt:
            bubbles.append(dict(b, text=txt))
    data["bubbles"] = bubbles
    cap = str(form.get("caption", data.get("caption") or "")).strip()[:120]
    data["caption"] = cap or None
    data["sfx"] = (str(form.get("sfx", data.get("sfx") or "")).strip()[:20]) or None
    p.data = data
    db.commit()
    return back(f"/admin/episodes/{p.episode_id}?msg=Panel {p.idx + 1} saved#panel-{p.id}")


@router.post("/panels/{panel_id}/regenerate", dependencies=auth)
async def regen_panel(panel_id: int, request: Request, db: Session = Depends(get_db)):
    from ..llm.pipeline import regenerate_panel
    from ..scheduler import run_in_background

    p = _panel(db, panel_id)
    form = await request.form()
    note = str(form.get("note", "")).strip()[:600]

    def job(s: Session, pid: int, note: str):
        panel = s.get(Panel, pid)
        regenerate_panel(s, panel.episode, panel, note)

    run_in_background(job, p.id, note)
    return back(f"/admin/episodes/{p.episode_id}?msg=Rewriting panel {p.idx + 1}... refresh in ~30s")


@router.post("/panels/{panel_id}/remove", dependencies=auth)
def remove_panel(panel_id: int, db: Session = Depends(get_db)):
    p = _panel(db, panel_id)
    p.removed = True
    for v in db.scalars(select(Veto).where(Veto.panel_id == p.id, Veto.resolution == "open")):
        v.resolution = "removed"
    db.commit()
    return back(f"/admin/episodes/{p.episode_id}?msg=Panel removed")


@router.post("/panels/{panel_id}/restore", dependencies=auth)
def restore_panel(panel_id: int, db: Session = Depends(get_db)):
    """Make a vetoed/removed panel visible again (after editing or regenerating it)."""
    p = _panel(db, panel_id)
    was_vetoed = p.hidden
    p.hidden = False
    p.removed = False
    for v in db.scalars(select(Veto).where(Veto.panel_id == p.id, Veto.resolution == "open")):
        v.resolution = "replaced" if was_vetoed else "restored"
    db.commit()
    return back(f"/admin/episodes/{p.episode_id}?msg=Panel visible again")


# ---------------------------------------------------------------- prompts
@router.get("/prompts", dependencies=auth)
def prompts_page(request: Request, db: Session = Depends(get_db)):
    return render(request, "admin/prompts.html", prompts=list(db.scalars(select(Prompt).order_by(Prompt.id))), counts=_counts(db))


@router.post("/prompts", dependencies=auth)
async def add_prompt(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    text = str(form.get("text", "")).strip()[:200]
    if text:
        db.add(Prompt(text=text, kind=str(form.get("kind", "general"))[:30] or "general"))
        db.commit()
    return back("/admin/prompts")


@router.post("/prompts/load", dependencies=auth)
def load_prompts(db: Session = Depends(get_db)):
    load_bank(db)
    return back("/admin/prompts")


@router.post("/prompts/{prompt_id}/toggle", dependencies=auth)
def toggle_prompt(prompt_id: int, db: Session = Depends(get_db)):
    p = db.get(Prompt, prompt_id)
    p.active = not p.active
    db.commit()
    return back("/admin/prompts")


# ---------------------------------------------------------------- metrics
@router.get("/metrics", dependencies=auth)
def metrics_page(request: Request, db: Session = Depends(get_db)):
    days = int(request.query_params.get("days", 21))
    gid = request.query_params.get("group")
    rows = metrics_svc.all_rows(db, days)
    if gid:
        rows = [r for r in rows if str(r["group_id"]) == gid]
    overall = metrics_svc.overall_by_day(metrics_svc.all_rows(db, days))
    groups = list(db.scalars(select(Group).order_by(Group.id)))
    eps = [r for r in rows if r["episode_id"]]
    tot = {
        "answer_rate": round(sum(r["answers"] for r in rows) / max(1, sum(r["members"] for r in rows)), 3),
        "read_rate": round(sum(r["readers"] for r in eps) / max(1, sum(r["members"] for r in eps)), 3),
        "reactions_per_ep": round(sum(r["reactions"] for r in eps) / max(1, len(eps)), 2),
        "comments_per_ep": round(sum(r["comments"] for r in eps) / max(1, len(eps)), 2),
        "shares": sum(r["shares"] for r in rows), "vetoes": sum(r["vetoes"] for r in rows),
        "cost": round(sum(r["group_llm_cost_usd_that_day"] for r in rows), 3),
        "cost_per_ep": round(sum(r["episode_llm_cost_usd"] for r in eps) / max(1, len(eps)), 4),
    }
    vetoes = list(db.scalars(select(Veto).order_by(Veto.created_at.desc()).limit(50)))
    return render(request, "admin/metrics.html", rows=list(reversed(rows)), overall=list(reversed(overall)), groups=groups,
                  gid=gid, days=days, tot=tot, vetoes=vetoes, counts=_counts(db))


@router.get("/metrics.csv", dependencies=auth)
def metrics_csv(request: Request, db: Session = Depends(get_db)):
    days = int(request.query_params.get("days", 60))
    csv_text = metrics_svc.to_csv(metrics_svc.all_rows(db, days))
    return Response(csv_text, media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="gangshow-metrics-{today_ist()}.csv"'})


@router.get("/llm", dependencies=auth)
def llm_calls(request: Request, db: Session = Depends(get_db)):
    calls = list(db.scalars(select(LLMCall).order_by(LLMCall.id.desc()).limit(200)))
    total = db.scalar(select(func.coalesce(func.sum(LLMCall.cost_usd), 0.0))) or 0
    return render(request, "admin/llm.html", calls=calls, total=round(total, 4), counts=_counts(db))


@router.get("/llm/{call_id}", dependencies=auth)
def llm_call(call_id: int, db: Session = Depends(get_db)):
    c = db.get(LLMCall, call_id)
    if c is None:
        raise HTTPException(404)
    return Response(f"STEP {c.step} attempt {c.attempt} ok={c.ok}\nERROR: {c.error}\n\n{c.prompt_text}\n\n=== RESPONSE ===\n{c.response_text}", media_type="text/plain; charset=utf-8")


# ---------------------------------------------------------------- alerts
@router.get("/alerts", dependencies=auth)
def alerts(request: Request, db: Session = Depends(get_db)):
    items = list(db.scalars(select(AdminAlert).order_by(AdminAlert.created_at.desc()).limit(200)))
    return render(request, "admin/alerts.html", items=items, counts=_counts(db))


@router.post("/alerts/seen", dependencies=auth)
def alerts_seen(db: Session = Depends(get_db)):
    for a in db.scalars(select(AdminAlert).where(AdminAlert.seen.is_(False))):
        a.seen = True
    db.commit()
    return back("/admin/alerts")


# ---------------------------------------------------------------- avatar test page
@router.get("/avatars", dependencies=auth)
def avatars(request: Request, db: Session = Depends(get_db)):
    return render(request, "admin/avatars.html", counts=_counts(db), skins=list(SKIN_TONES), styles=HAIR_STYLES,
                  hair=list(HAIR_COLOURS), accs=ACCESSORIES, outfits=list(OUTFIT_COLOURS), exprs=EXPRESSIONS, poses=POSES)
