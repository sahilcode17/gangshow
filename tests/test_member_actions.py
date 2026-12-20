"""Share gating, veto, delete-my-data."""
from datetime import date, datetime
from io import BytesIO

from PIL import Image
from sqlalchemy import func, select

from app.comic import MemberInfo, build_panel_view
from app.llm.pipeline import generate_episode, update_memory
from app.models import (
    AdminAlert, Answer, Comment, DailyPrompt, Episode, GroupMemory, LLMCall, Membership, Panel, Reaction, Share, User, Veto,
)
from app.services import memory as memory_svc
from app.services.episodes import approve, can_share, members_map
from app.storage import get_storage

from . import llm_fixtures as F
from .conftest import ScriptedBackend, freeze, login_member, make_group

D = date(2026, 12, 10)


def published_episode(db, g, ms):
    ids = [m.id for m in ms]
    be = ScriptedBackend({"planner": [F.planner(ids)], "writer": [F.writer(ids)], "safety": [F.SAFE], "memory": [F.memory(ids)]})
    ep = generate_episode(db, g.id, D, backend=be)
    freeze(datetime(2026, 12, 11, 9, 0))
    approve(db, ep)
    update_memory(db, ep, backend=be)
    assert ep.status == "published"
    return ep


# ---------------------------------------------------------------- share
def test_share_requires_everyone_in_panel(db, client):
    g, (arjun, meera, kabir) = make_group(db, answers_on=D)  # kabir: share off
    ep = published_episode(db, g, [arjun, meera, kabir])
    p_am = ep.panels[0]  # arjun + meera (both allow)
    p_solo = ep.panels[2]  # arjun only
    members = members_map(db, g.id)
    assert can_share(p_am, members)
    assert can_share(p_solo, members)
    p_am.data = F.panel(arjun.id, kabir.id)
    db.commit()
    assert not can_share(p_am, members_map(db, g.id))  # kabir didn't allow
    # endpoint enforces it and logs shares
    login_member(client, arjun)
    assert client.post(f"/g/{g.id}/p/{p_am.id}/share").status_code == 403
    assert client.post(f"/g/{g.id}/p/{p_solo.id}/share").status_code == 200
    assert db.scalar(select(func.count()).select_from(Share)) == 1
    # share button only rendered for shareable panels
    html = client.get(f"/g/{g.id}/e/{ep.id}").text
    assert f'data-share="{p_solo.id}"' in html and f'data-share="{p_am.id}"' not in html


def test_unpublished_or_hidden_panels_never_shareable(db):
    g, ms = make_group(db, answers_on=D)
    ep = published_episode(db, g, ms)
    p = ep.panels[2]
    members = members_map(db, g.id)
    p.hidden = True
    assert not can_share(p, members)
    p.hidden = False
    ep.status = "draft"
    assert not can_share(p, members)


# ---------------------------------------------------------------- veto
def test_veto_hides_panel_immediately(db, client):
    g, (arjun, meera, kabir) = make_group(db, answers_on=D)
    ep = published_episode(db, g, [arjun, meera, kabir])
    p = ep.panels[0]  # arjun + meera
    login_member(client, meera)
    before = client.get(f"/g/{g.id}/e/{ep.id}").text
    assert f'id="panel-{p.id}"' in before
    r = client.post(f"/g/{g.id}/p/{p.id}/veto", data={"reason": "not comfortable"})
    assert r.status_code == 200 and "taken down" in r.text
    db.expire_all()
    assert db.get(Panel, p.id).hidden is True
    v = db.scalar(select(Veto))
    assert v.reason == "not comfortable" and v.resolution == "open"
    assert db.scalar(select(AdminAlert).where(AdminAlert.kind == "veto"))
    # hidden for everyone else, right away
    login_member(client, arjun)
    after = client.get(f"/g/{g.id}/e/{ep.id}").text
    assert f'id="panel-{p.id}"' not in after and "taken down" in after


def test_cannot_veto_panel_you_are_not_in(db, client):
    g, (arjun, meera, kabir) = make_group(db, answers_on=D)
    ep = published_episode(db, g, [arjun, meera, kabir])
    login_member(client, kabir)
    r = client.post(f"/g/{g.id}/p/{ep.panels[0].id}/veto", data={"reason": "x"})
    assert r.status_code == 403
    db.expire_all()
    assert db.get(Panel, ep.panels[0].id).hidden is False


# ---------------------------------------------------------------- delete my data
def _jpeg_with_gps() -> bytes:
    img = Image.new("RGB", (3000, 2000), (200, 100, 50))
    exif = Image.Exif()
    exif[0x8825] = {2: (12, 58, 0)}  # GPSInfo
    exif[0x010F] = "PhoneMaker"
    buf = BytesIO()
    img.save(buf, "JPEG", exif=exif)
    return buf.getvalue()


def test_delete_my_data(db, client):
    g, (arjun, meera, kabir) = make_group(db)
    freeze(datetime(2026, 12, 10, 19, 0))
    login_member(client, meera)
    r = client.post(f"/g/{g.id}/answer", data={"text": "Meera made a spreadsheet for brunch", "photo_caption": "the sheet"},
                    files={"photo": ("p.jpg", _jpeg_with_gps(), "image/jpeg")}, follow_redirects=False)
    assert r.status_code == 303, r.text
    ans = db.scalar(select(Answer).where(Answer.membership_id == meera.id))
    key = ans.photo_key
    stored = get_storage().get(key)
    img = Image.open(BytesIO(stored))
    assert max(img.size) == 1280 and not img.getexif()  # resized, EXIF/GPS stripped
    login_member(client, arjun)
    client.post(f"/g/{g.id}/answer", data={"text": "Meera's sheet has 14 tabs"})

    ids = [arjun.id, meera.id, kabir.id]
    w = F.writer(ids)
    w["panels"][1] = F.panel(meera.id, arjun.id, text="Meera here: brunch plan v14 is live.")
    w["panels"][1]["photo_answer_id"] = ans.id
    be = ScriptedBackend({"planner": [F.planner(ids)], "writer": [w], "safety": [F.SAFE], "memory": [F.memory(ids)]})
    ep = generate_episode(db, g.id, date(2026, 12, 10), backend=be)
    freeze(datetime(2026, 12, 11, 9, 0))
    approve(db, ep)
    update_memory(db, ep, backend=be)
    login_member(client, meera)
    client.post(f"/g/{g.id}/e/{ep.id}/comment", data={"text": "lol"})
    client.post(f"/g/{g.id}/e/{ep.id}/react", data={"emoji": "😂"})
    assert str(meera.id) in str(memory_svc.current_data(db, g.id)["character_notes"])
    meera_user_id, meera_mid = meera.user_id, meera.id
    old_token = meera.user.token

    r = client.post(f"/g/{g.id}/delete-my-data", data={"confirm_text": "DELETE"})
    assert r.status_code == 200 and "data is gone" in r.text
    db.expire_all()

    # answers + photos gone
    assert db.scalar(select(func.count()).select_from(Answer).where(Answer.membership_id == meera_mid)) == 0
    assert get_storage().get(key) is None
    # character gone
    m = db.get(Membership, meera_mid)
    assert m.status == "deleted" and m.avatar == {} and m.traits == [] and m.off_limits == [] and m.display_name == "Former member"
    # comments/reactions gone
    assert db.scalar(select(func.count()).select_from(Comment).where(Comment.membership_id == meera_mid)) == 0
    assert db.scalar(select(func.count()).select_from(Reaction).where(Reaction.membership_id == meera_mid)) == 0
    # memory notes deleted from every version
    for row in db.scalars(select(GroupMemory).where(GroupMemory.group_id == g.id)):
        assert str(meera_mid) not in row.data.get("character_notes", {})
        assert "Meera" not in str(row.data)
    # past panels: placeholder silhouette, name and photo removed
    ep = db.get(Episode, ep.id)
    p = ep.panels[1]
    assert "Meera" not in str(p.data) and p.data.get("photo_answer_id") is None
    view = build_panel_view(p.data, members_map(db, g.id))
    assert "is-placeholder" in str(view["characters"][0]["svg"]) and view["characters"][0]["name"] == "???"
    assert "Meera" not in str(ep.inputs) and "spreadsheet for brunch" not in str(ep.inputs)
    # raw LLM logs scrubbed (they contained her answer)
    assert all("spreadsheet for brunch" not in (c.prompt_text or "") for c in db.scalars(select(LLMCall)))
    # personal link and cookie dead
    u = db.get(User, meera_user_id)
    assert u.deleted_at is not None and u.token != old_token
    assert client.get(f"/m/{old_token}").status_code == 404
    # the episode still renders for others
    login_member(client, arjun)
    html = client.get(f"/g/{g.id}/e/{ep.id}").text
    assert "is-placeholder" in html and "Meera" not in html


def test_leave_group_writes_character_out(db, client):
    g, (arjun, meera, kabir) = make_group(db, answers_on=D)
    login_member(client, kabir)
    r = client.post(f"/g/{g.id}/leave", data={"confirm": "on"})
    assert r.status_code == 200
    from app.llm.pipeline import build_context

    ctx = build_context(db, g, D)
    assert [c["name"] for c in ctx["cast"]] == ["Arjun", "Meera"]
    assert ctx["departures"][0]["name"] == "Kabir"
    assert client.get(f"/g/{g.id}").status_code == 403  # no longer a member
