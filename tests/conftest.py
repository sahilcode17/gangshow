import os
import tempfile

_TMP = tempfile.mkdtemp(prefix="gangshow-test-")
os.environ.update(
    DATABASE_URL=f"sqlite:///{_TMP}/test.db",
    SCHEDULER_ENABLED="false",
    LLM_MODE="fake",
    UPLOAD_DIR=f"{_TMP}/uploads",
    STORAGE_BACKEND="local",
    SECRET_KEY="test-secret",
    ADMIN_EMAIL="admin@example.com",
    # bcrypt("admin")
    ADMIN_PASSWORD_HASH="$2b$12$Ce4nhQify9vkWJoJPh1oQOn3R5BehoS4T2bpm6jLH2n4gYEKgdsiu",
    DEV_ALWAYS_OPEN="false",
)

import json  # noqa: E402
from datetime import date, datetime, timedelta  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import db as dbmod  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import Base  # noqa: E402
from app.llm import client as llm_client  # noqa: E402
from app.llm.client import LLMResult  # noqa: E402
from app.models import Answer, DailyPrompt, Group, Membership, Prompt, User  # noqa: E402
from app.security import limiter  # noqa: E402
from app.storage import reset_storage  # noqa: E402
from app.timeutil import IST, set_now  # noqa: E402

settings.reload()


class ScriptedBackend:
    """Returns queued responses per step; records every call."""

    def __init__(self, script: dict[str, list]):
        self.script = {k: list(v) for k, v in script.items()}
        self.calls: list[tuple[str, str, str]] = []

    def complete(self, step, system, user):
        self.calls.append((step, system, user))
        q = self.script.get(step)
        if not q:
            raise AssertionError(f"no scripted response left for step {step}")
        item = q.pop(0) if len(q) > 1 else q[0]
        text = item if isinstance(item, str) else json.dumps(item)
        return LLMResult(text, 1000, 500, "scripted")


@pytest.fixture(autouse=True)
def _fresh_db():
    Base.metadata.drop_all(dbmod.engine)
    Base.metadata.create_all(dbmod.engine)
    limiter.reset()
    reset_storage()
    llm_client.set_backend(None)
    set_now(None)
    yield
    set_now(None)
    llm_client.set_backend(None)


@pytest.fixture
def db():
    s = dbmod.SessionLocal()
    yield s
    s.close()


@pytest.fixture
def client():
    from app.main import create_app

    with TestClient(create_app(start_scheduler=False)) as c:
        c.get("/healthz")
        c.get("/")  # sets the CSRF cookie
        c.headers["X-CSRF-Token"] = c.cookies.get("gs_csrf")
        yield c


def freeze(dt: datetime):
    set_now(dt.replace(tzinfo=IST) if dt.tzinfo is None else dt)


CAST = [
    ("Arjun", ["always late", "corporate slave", "chai addict"], ["dating"], "", "savage", True),
    ("Meera", ["the planner", "foodie", "overthinker"], ["family"], "", "medium", True),
    ("Kabir", ["gym rat", "chaos agent", "meme lord"], ["work"], "my ex Rohini", "gentle", False),
]


def make_group(db, n=3, language="english", answers_on: date | None = None) -> tuple[Group, list[Membership]]:
    db.add(Prompt(text="What annoyed you most today?"))
    g = Group(name="Test Gang", language=language)
    db.add(g)
    db.flush()
    members = []
    for name, traits, off, off_text, roast, share in CAST[:n]:
        u = User()
        db.add(u)
        db.flush()
        m = Membership(user_id=u.id, group_id=g.id, display_name=name, status="active", age_confirmed=True,
                       consent_at=datetime(2026, 12, 1), joined_at=datetime(2026, 12, 1), character_done=True,
                       avatar={"hair_style": "short"}, traits=traits, off_limits=off, off_limits_text=off_text,
                       roast_level=roast, share_allowed=share)
        db.add(m)
        members.append(m)
    db.flush()
    if answers_on:
        dp = DailyPrompt(group_id=g.id, date=answers_on, prompt_id=db.query(Prompt).first().id)
        db.add(dp)
        db.flush()
        for m in members[:2]:
            db.add(Answer(daily_prompt_id=dp.id, membership_id=m.id, text=f"{m.display_name}'s day was chaos."))
    db.commit()
    return g, members


def login_member(client, m: Membership):
    r = client.get(f"/m/{m.user.token}", follow_redirects=False)
    assert r.status_code == 303
    return r


def login_admin(client):
    r = client.post("/admin/login", data={"email": "admin@example.com", "password": "admin", "next": "/admin"}, follow_redirects=False)
    assert r.status_code == 303
