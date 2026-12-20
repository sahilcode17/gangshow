"""Join flow, answers, publish schedule, votes, admin pages, metrics."""
from datetime import date, datetime, timedelta

from sqlalchemy import func, select

from app.llm.pipeline import generate_episode, update_memory
from app.models import Answer, Ballot, Episode, Event, Group, Membership, Prompt, SundayVote, User
from app.services.episodes import approve, publish_due
from app.timeutil import set_now

from . import llm_fixtures as F
from .conftest import ScriptedBackend, freeze, login_admin, login_member, make_group

CHAR = {"skin": "tan", "hair_style": "curly", "hair_colour": "ginger", "accessory": "cap", "outfit": "teal",
        "traits": ["foodie", "chill", "gym rat"], "custom_trait": "loves dosa", "off_limits": ["money"],
        "off_limits_text": "my job", "roast_level": "medium"}


def test_join_flow_with_age_gate_consent_and_character(db, client):
    g = Group(name="Gang")
    db.add(g)
    db.commit()
    url = f"/join/{g.invite_token}"
    assert "18 or older" in client.get(url).text
    r = client.post(url, data={"display_name": "Tara"})
    assert r.status_code == 400 and "18 or older" in r.text
    assert db.scalar(select(func.count()).select_from(Membership)) == 0  # blocked
    r = client.post(url, data={"display_name": "Tara", "age_ok": "on"}, follow_redirects=False)
    assert r.headers["location"] == f"/g/{g.id}/consent"
    # can't skip consent
    assert client.get(f"/g/{g.id}", follow_redirects=False).headers["location"] == f"/g/{g.id}/consent"
    assert client.post(f"/g/{g.id}/consent", data={}).status_code == 400
    assert client.post(f"/g/{g.id}/consent", data={"agree": "on"}, follow_redirects=False).status_code == 303
    page = client.get(f"/g/{g.id}/character").text
    assert "Off-limits" in page and "Roast level" in page
    bad = dict(CHAR, traits=["foodie"])
    assert client.post(f"/g/{g.id}/character", data=bad).status_code == 400  # needs exactly 3
    r = client.post(f"/g/{g.id}/character", data=CHAR, follow_redirects=False)
    assert r.headers["location"] == f"/g/{g.id}?welcome=1"
    m = db.scalar(select(Membership))
    db.refresh(m)
    assert m.status == "active" and m.avatar["accessory"] == "cap" and m.off_limits == ["money"] and m.share_allowed is False
    home = client.get(f"/g/{g.id}?welcome=1").text
    assert f"/m/{m.user.token}" in home  # personal link shown to save


def test_join_closed_and_full(db, client):
    g, ms = make_group(db)
    g.joining_open = False
    db.commit()
    assert "isn't taking new members" in client.get(f"/join/{g.invite_token}").text
    g.joining_open = True
    db.commit()
    for i in range(5):
        u = User()
        db.add(u)
        db.flush()
        db.add(Membership(user_id=u.id, group_id=g.id, display_name=f"X{i}", status="active"))
    db.commit()  # 8 members now
    r = client.post(f"/join/{g.invite_token}", data={"display_name": "Nine", "age_ok": "on"})
    assert "isn't taking new members" in r.text


def test_same_user_can_join_two_groups(db, client):
    g1, (a, *_) = make_group(db)
    g2 = Group(name="Second")
    db.add(g2)
    db.commit()
    login_member(client, a)
    client.post(f"/join/{g2.invite_token}", data={"display_name": "Arjun", "age_ok": "on"})
    assert db.scalar(select(func.count()).select_from(Membership).where(Membership.user_id == a.user_id)) == 2


def test_csrf_required(db, client):
    g, (a, *_) = make_group(db)
    login_member(client, a)
    del client.headers["X-CSRF-Token"]
    assert client.post(f"/g/{g.id}/leave", data={"confirm": "on"}).status_code == 403
    assert client.post(f"/g/{g.id}/leave", data={"confirm": "on", "csrf_token": client.cookies.get("gs_csrf")}).status_code == 200


def test_personal_link_regeneration(db, client):
    g, (a, *_) = make_group(db)
    old = a.user.token
    login_admin(client)
    client.post(f"/admin/members/{a.id}/regen-link")
    db.refresh(a.user)
    assert a.user.token != old
    assert client.get(f"/m/{old}").status_code == 404
    assert client.get(f"/m/{a.user.token}", follow_redirects=False).status_code == 303


def test_answer_window_edit_and_status(db, client):
    g, (a, b, c) = make_group(db)
    login_member(client, a)
    freeze(datetime(2026, 12, 10, 16, 0))
    assert client.post(f"/g/{g.id}/answer", data={"text": "too early"}).status_code == 403
    freeze(datetime(2026, 12, 10, 18, 0))
    assert client.post(f"/g/{g.id}/answer", data={"text": "x" * 281}).status_code == 400
    assert client.post(f"/g/{g.id}/answer", data={"text": "first"}, follow_redirects=False).status_code == 303
    assert client.post(f"/g/{g.id}/answer", data={"text": "edited"}, follow_redirects=False).status_code == 303
    assert [x.text for x in db.scalars(select(Answer))] == ["edited"]
    page = client.get(f"/g/{g.id}/today").text
    assert "✅ Arjun" in page and "⏳ Meera" in page and "edited" in page
    assert "first" not in page
    login_member(client, b)
    assert "edited" not in client.get(f"/g/{g.id}/today").text  # names only, not content
    freeze(datetime(2026, 12, 10, 23, 31))
    assert client.post(f"/g/{g.id}/answer", data={"text": "late"}).status_code == 403
    names = [e.name for e in db.scalars(select(Event))]
    assert "answer_submitted" in names and "prompt_viewed" in names


def test_rate_limit_on_join(db, client):
    g = Group(name="Gang")
    db.add(g)
    db.commit()
    codes = [client.post(f"/join/{g.invite_token}", data={"display_name": ""}).status_code for _ in range(12)]
    assert 429 in codes


def _draft(db, g, ms, d=date(2026, 12, 10), directions=None):
    ids = [m.id for m in ms]
    be = ScriptedBackend({"planner": [F.planner(ids, directions)], "writer": [F.writer(ids)], "safety": [F.SAFE], "memory": [F.memory(ids)]})
    return generate_episode(db, g.id, d, backend=be), be


def test_publish_at_8am_and_late_approval(db):
    g, ms = make_group(db, answers_on=date(2026, 12, 10))
    ep, be = _draft(db, g, ms)
    freeze(datetime(2026, 12, 11, 7, 0))
    approve(db, ep)
    assert ep.status == "approved"  # waits for 08:00
    assert publish_due(db) == 0
    freeze(datetime(2026, 12, 11, 8, 0, 1))
    assert publish_due(db) == 1
    db.refresh(ep)
    assert ep.status == "published" and ep.number == 1
    # an episode approved after 08:00 publishes immediately
    ep2, _ = _draft(db, g, ms, date(2026, 12, 11))
    freeze(datetime(2026, 12, 12, 10, 0))
    approve(db, ep2)
    assert ep2.status == "published" and ep2.number == 2


def test_drafts_are_invisible_to_members(db, client):
    g, ms = make_group(db, answers_on=date(2026, 12, 10))
    ep, _ = _draft(db, g, ms)
    login_member(client, ms[0])
    assert client.get(f"/g/{g.id}/e/{ep.id}").status_code == 404
    assert ep.title not in client.get(f"/g/{g.id}").text


def test_sunday_vote_flow(db, client):
    g, ms = make_group(db, answers_on=date(2026, 12, 12))  # Saturday answers -> publishes Sunday
    ep, be = _draft(db, g, ms, date(2026, 12, 12), directions=["A road trip that never leaves Bangalore", "A mysterious new flatmate"])
    assert "next_week_directions" in be.calls[0][1]
    v = db.scalar(select(SundayVote))
    assert v.vote_date == date(2026, 12, 13) and len(v.options) == 2
    freeze(datetime(2026, 12, 13, 10, 0))
    approve(db, ep)
    for m, opt in zip(ms, [1, 1, 0]):
        login_member(client, m)
        assert "Sunday vote" in client.get(f"/g/{g.id}").text
        assert client.post(f"/g/{g.id}/vote", data={"option": opt}).status_code == 200
    assert db.scalar(select(func.count()).select_from(Ballot)) == 3
    # Monday night: next planner gets the winning direction
    freeze(datetime(2026, 12, 15, 1, 0))
    from app.llm.pipeline import build_context

    ctx = build_context(db, g, date(2026, 12, 14))
    assert ctx["vote_result"] == "A mysterious new flatmate"


def test_reader_reactions_comments_and_events(db, client):
    g, ms = make_group(db, answers_on=date(2026, 12, 10))
    ep, be = _draft(db, g, ms)
    freeze(datetime(2026, 12, 11, 9, 0))
    approve(db, ep)
    update_memory(db, ep, backend=be)
    login_member(client, ms[1])
    html = client.get(f"/g/{g.id}/e/{ep.id}").text
    assert "Episode 1" in html and ep.title in html and "To be continued" in html
    p = ep.panels[0]
    r = client.post(f"/g/{g.id}/e/{ep.id}/react", data={"emoji": "😂", "panel_id": p.id})
    assert r.status_code == 200 and "react on" in r.text
    assert client.post(f"/g/{g.id}/e/{ep.id}/react", data={"emoji": "😂"}).status_code == 200
    assert client.post(f"/g/{g.id}/e/{ep.id}/react", data={"emoji": "🤡"}).status_code == 400
    assert client.post(f"/g/{g.id}/e/{ep.id}/comment", data={"text": "x" * 301}).status_code == 400
    r = client.post(f"/g/{g.id}/e/{ep.id}/comment", data={"text": "I feel seen"})
    assert "I feel seen" in r.text
    client.post(f"/g/{g.id}/e/{ep.id}/finished")
    client.post(f"/g/{g.id}/e/{ep.id}/finished")
    client.post(f"/g/{g.id}/e/{ep.id}/readtime", data={"seconds": "42"})
    evs = [e.name for e in db.scalars(select(Event))]
    assert evs.count("episode_finished") == 1
    for name in ("episode_opened", "reaction_added", "comment_added"):
        assert name in evs
    opened = db.scalar(select(Event).where(Event.name == "episode_opened"))
    assert opened.data["read_seconds"] == 42
    assert "Previously on" in client.get(f"/g/{g.id}/recap").text
    assert ep.title in client.get(f"/g/{g.id}/recap").text
    assert client.get(f"/g/{g.id}/wrapped/1").status_code == 200
    r = client.post(f"/g/{g.id}/settings", data=CHAR, follow_redirects=False)
    assert r.status_code == 303
    assert "settings_changed" in [e.name for e in db.scalars(select(Event))]


def test_admin_pages_and_metrics(db, client):
    g, ms = make_group(db, answers_on=date(2026, 12, 10))
    ep, be = _draft(db, g, ms)
    freeze(datetime(2026, 12, 11, 9, 0))
    assert client.get("/admin", follow_redirects=False).status_code == 303  # login required
    login_admin(client)
    urls = ["/admin", f"/admin/groups/{g.id}", "/admin/review", f"/admin/episodes/{ep.id}", "/admin/prompts",
            "/admin/metrics", f"/admin/metrics?group={g.id}", "/admin/llm", "/admin/alerts", "/admin/avatars",
            f"/admin/groups/{g.id}/memory", f"/g/{g.id}", f"/g/{g.id}/e/{ep.id}"]
    for u in urls:
        r = client.get(u)
        assert r.status_code == 200, (u, r.status_code, r.text[:300])
    page = client.get(f"/admin/episodes/{ep.id}").text
    assert "Planner beats" in page and "Safety" in page and "Inputs" in page and "$" in page
    # inline edit
    p = ep.panels[0]
    client.post(f"/admin/panels/{p.id}/edit", data={"bubble_0": "Edited by the showrunner", "bubble_1": "", "caption": "NEW"})
    db.expire_all()
    p = db.get(type(p), p.id)
    assert p.data["bubbles"] == [dict(p.data["bubbles"][0], text="Edited by the showrunner")] and p.data["caption"] == "NEW"
    # approve -> published (after 8am) ; whatsapp message mentions it
    client.post(f"/admin/episodes/{ep.id}/approve")
    db.expire_all()
    assert db.get(Episode, ep.id).status == "published"
    assert "is out 👀" in client.get(f"/admin/groups/{g.id}").text
    csv_text = client.get("/admin/metrics.csv").text
    head, *rows = csv_text.strip().splitlines()
    assert "answer_rate" in head and "read_rate" in head and "episode_llm_cost_usd" in head
    row = next(r for r in rows if "2026-12-10" in r)
    assert ",3,2,0.667," in row  # 3 members, 2 answers
    # prompt bank management
    client.post("/admin/prompts", data={"text": "New prompt?", "kind": "test"})
    pr = db.scalar(select(Prompt).where(Prompt.text == "New prompt?"))
    client.post(f"/admin/prompts/{pr.id}/toggle")
    db.refresh(pr)
    assert pr.active is False


def test_nightly_job_never_crashes(db, monkeypatch):
    from app import scheduler

    g, ms = make_group(db, answers_on=date(2026, 12, 10))
    freeze(datetime(2026, 12, 11, 1, 0))

    def boom(*a, **k):
        raise RuntimeError("kaboom")

    monkeypatch.setattr("app.llm.pipeline.build_context", boom)
    scheduler.job_generate()
    db.expire_all()
    ep = db.scalar(select(Episode))
    assert ep.status == "failed" and "kaboom" in ep.error
    assert "kaboom" in db.get(Group, g.id).last_error


def test_photos_are_private(db, client):
    g, (a, b, c) = make_group(db)
    g2, (x, *_) = make_group(db)
    freeze(datetime(2026, 12, 10, 18, 0))
    login_member(client, a)
    from .test_member_actions import _jpeg_with_gps

    client.post(f"/g/{g.id}/answer", data={"text": "pic"}, files={"photo": ("p.jpg", _jpeg_with_gps(), "image/jpeg")})
    ans = db.scalar(select(Answer).where(Answer.photo_key.isnot(None)))
    assert client.get(f"/photo/{ans.id}").status_code == 200
    login_member(client, x)  # other group
    assert client.get(f"/photo/{ans.id}").status_code == 403
    client.cookies.clear()
    assert client.get(f"/photo/{ans.id}").status_code == 403


def test_nightly_job_skips_groups_with_no_answers(db):
    from app import scheduler

    g, ms = make_group(db)  # no answers
    freeze(datetime(2026, 12, 11, 1, 0))
    scheduler.job_generate()
    assert db.scalar(select(func.count()).select_from(Episode)) == 0
