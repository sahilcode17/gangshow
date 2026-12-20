"""Template setup shared by all routes."""
from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from . import avatar as av
from .comic import BACKGROUNDS, background_svg
from .config import BASE_DIR, settings
from .safety_rules import OFF_LIMITS_TOPICS
from .security import csrf_token, is_admin
from .services.episodes import REACTION_EMOJI
from .timeutil import fmt_ist, now_ist

templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
TRAITS = [
    "always late", "foodie", "overthinker", "gym rat", "chaos agent", "the planner", "sleep-deprived",
    "drama queen", "chill", "corporate slave", "night owl", "group therapist", "meme lord", "chai addict",
    "shopaholic", "voice-note sender", "plant parent", "cricket expert", "never replies", "main character",
]
g = templates.env.globals
g.update(
    csrf_token=csrf_token, settings=settings, fmt_ist=fmt_ist, avatar_svg=av.render_avatar_svg,
    SKIN_TONES=av.SKIN_TONES, HAIR_STYLES=av.HAIR_STYLES, HAIR_COLOURS=av.HAIR_COLOURS,
    ACCESSORIES=av.ACCESSORIES, OUTFIT_COLOURS=av.OUTFIT_COLOURS, EXPRESSIONS=av.EXPRESSIONS, POSES=av.POSES,
    TRAITS=TRAITS, OFF_LIMITS_TOPICS=OFF_LIMITS_TOPICS, REACTION_EMOJI=REACTION_EMOJI, BACKGROUNDS=BACKGROUNDS,
    is_admin=is_admin, now_ist=now_ist, bg_svg=background_svg,
)


def render(request: Request, template_name: str, status_code: int = 200, **ctx: Any) -> HTMLResponse:
    return templates.TemplateResponse(request, template_name, ctx, status_code=status_code)
