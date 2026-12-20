"""Auth (admin password + member secret links), CSRF and rate limiting."""
from __future__ import annotations

import hmac
import secrets
import threading
import time
from collections import defaultdict, deque

import bcrypt
from fastapi import Depends, HTTPException, Request
from itsdangerous import BadSignature, TimestampSigner
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .db import get_db
from .models import Group, Membership, User

ADMIN_COOKIE = "gs_admin"
MEMBER_COOKIE = "gs_user"
CSRF_COOKIE = "gs_csrf"
ADMIN_MAX_AGE = 30 * 24 * 3600
MEMBER_MAX_AGE = 400 * 24 * 3600  # long-lived


def _signer(salt: str) -> TimestampSigner:
    return TimestampSigner(settings.secret_key, salt=salt)


# ---------------------------------------------------------------- admin
def check_admin_password(email: str, password: str) -> bool:
    if not hmac.compare_digest(email.strip().lower(), settings.admin_email):
        return False
    try:
        return bcrypt.checkpw(password.encode(), settings.admin_password_hash.encode())
    except ValueError:
        return False


def admin_cookie_value() -> str:
    return _signer("admin").sign(settings.admin_email).decode()


def is_admin(request: Request) -> bool:
    raw = request.cookies.get(ADMIN_COOKIE)
    if not raw:
        return False
    try:
        val = _signer("admin").unsign(raw, max_age=ADMIN_MAX_AGE).decode()
    except BadSignature:
        return False
    return hmac.compare_digest(val, settings.admin_email)


class AdminRequired(Exception):
    pass


def require_admin(request: Request) -> bool:
    if not is_admin(request):
        raise AdminRequired()
    return True


# ---------------------------------------------------------------- members
def member_cookie_value(user: User) -> str:
    return _signer("member").sign(user.token).decode()


def current_user(request: Request, db: Session) -> User | None:
    raw = request.cookies.get(MEMBER_COOKIE)
    if not raw:
        return None
    try:
        token = _signer("member").unsign(raw, max_age=MEMBER_MAX_AGE).decode()
    except BadSignature:
        return None
    user = db.scalar(select(User).where(User.token == token))
    if user is None or user.deleted_at is not None:
        return None
    return user


class MemberRequired(Exception):
    pass


def get_user(request: Request, db: Session = Depends(get_db)) -> User:
    user = current_user(request, db)
    if user is None:
        raise MemberRequired()
    return user


def membership_for(db: Session, user: User | None, group_id: int, statuses=("active",)) -> Membership | None:
    if user is None:
        return None
    return db.scalar(
        select(Membership).where(
            Membership.user_id == user.id,
            Membership.group_id == group_id,
            Membership.status.in_(statuses),
        )
    )


class GroupAccess:
    """Resolved viewer of a group page: a member, or the admin previewing."""

    def __init__(self, group: Group, member: Membership | None, admin: bool):
        self.group = group
        self.member = member
        self.admin = admin


def group_access(group_id: int, request: Request, db: Session = Depends(get_db)) -> GroupAccess:
    group = db.get(Group, group_id)
    if group is None:
        raise HTTPException(404)
    user = current_user(request, db)
    m = membership_for(db, user, group_id, statuses=("active", "pending"))
    if m is not None:
        if not m.character_done:
            raise SetupIncomplete(m)
        return GroupAccess(group, m, is_admin(request))
    if is_admin(request):
        return GroupAccess(group, None, True)
    if user is None:
        raise MemberRequired()
    raise HTTPException(403, "You are not a member of this group.")


class SetupIncomplete(Exception):
    def __init__(self, m: Membership):
        self.membership = m


# ---------------------------------------------------------------- CSRF
def csrf_token(request: Request) -> str:
    tok = getattr(request.state, "csrf", None)
    if not tok:
        tok = request.cookies.get(CSRF_COOKIE) or secrets.token_urlsafe(24)
        request.state.csrf = tok
    return tok


async def csrf_protect(request: Request) -> None:
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    cookie = request.cookies.get(CSRF_COOKIE, "")
    sent = request.headers.get("x-csrf-token", "")
    if not sent:
        ctype = request.headers.get("content-type", "")
        if "form" in ctype:
            form = await request.form()
            sent = str(form.get("csrf_token", ""))
    if not cookie or not sent or not hmac.compare_digest(cookie, sent):
        raise HTTPException(403, "CSRF check failed. Reload the page and try again.")


# ---------------------------------------------------------------- rate limit
class RateLimiter:
    """In-process sliding window. Fine for a single worker."""

    def __init__(self) -> None:
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, window_s: int) -> bool:
        now = time.monotonic()
        with self._lock:
            q = self._hits[key]
            while q and q[0] <= now - window_s:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            return True

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = RateLimiter()


def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def rate_limit(request: Request, bucket: str, limit: int, window_s: int = 60) -> None:
    if not limiter.hit(f"{bucket}:{client_ip(request)}", limit, window_s):
        raise HTTPException(429, "Too many requests. Slow down a little and try again.")
