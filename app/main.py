from __future__ import annotations

import logging
import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from .config import BASE_DIR, settings
from .security import CSRF_COOKIE, AdminRequired, MemberRequired, SetupIncomplete
from .web import render

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def create_app(start_scheduler: bool | None = None) -> FastAPI:
    from .routes import admin, member, public

    run_sched = settings.scheduler_enabled if start_scheduler is None else start_scheduler

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        log = logging.getLogger("gangshow")
        if settings.secret_key == "dev-secret-change-me":
            log.warning("SECRET_KEY is the dev default - set a real one before inviting anyone.")
        if settings.admin_password_hash.startswith("$2b$12$Ce4nhQify9vkWJoJPh1oQO"):
            log.warning("ADMIN_PASSWORD_HASH is the default ('admin') - run `make hash PASSWORD=...`.")
        if run_sched:
            from . import scheduler

            scheduler.start()
        yield
        if run_sched:
            from . import scheduler

            scheduler.shutdown()

    app = FastAPI(title="GangShow", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
    app.include_router(public.router)
    app.include_router(member.router)
    app.include_router(admin.router)

    @app.middleware("http")
    async def csrf_cookie(request: Request, call_next):
        if not request.cookies.get(CSRF_COOKIE):
            request.state.csrf = secrets.token_urlsafe(24)
        response = await call_next(request)
        tok = getattr(request.state, "csrf", None)
        if tok and not request.cookies.get(CSRF_COOKIE):
            response.set_cookie(CSRF_COOKIE, tok, max_age=400 * 24 * 3600, httponly=False, samesite="lax", secure=settings.cookie_secure)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        return response

    @app.exception_handler(AdminRequired)
    async def _admin_required(request: Request, exc: AdminRequired):
        return RedirectResponse(f"/admin/login?next={request.url.path}", status_code=303)

    @app.exception_handler(MemberRequired)
    async def _member_required(request: Request, exc: MemberRequired):
        return render(request, "member/need_link.html", status_code=401)

    @app.exception_handler(SetupIncomplete)
    async def _setup(request: Request, exc: SetupIncomplete):
        m = exc.membership
        step = "consent" if m.consent_at is None else "character"
        return RedirectResponse(f"/g/{m.group_id}/{step}", status_code=303)

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException):
        if request.headers.get("hx-request"):
            return HTMLResponse(f'<div class="flash error">{exc.detail}</div>', status_code=exc.status_code)
        return render(request, "error.html", status_code=exc.status_code, code=exc.status_code, detail=exc.detail)

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    return app


app = create_app()
