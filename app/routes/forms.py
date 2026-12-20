"""Shared form parsing for character setup/settings."""
from __future__ import annotations

from typing import Any

from starlette.datastructures import FormData

from ..avatar import normalize_avatar
from ..safety_rules import OFF_LIMITS_TOPICS
from ..web import TRAITS


class FormError(ValueError):
    pass


def parse_character(form: FormData) -> dict[str, Any]:
    avatar = normalize_avatar({k: form.get(k) for k in ("skin", "hair_style", "hair_colour", "accessory", "outfit")})
    traits = [t for t in form.getlist("traits") if t in TRAITS]
    if len(traits) != 3:
        raise FormError("Pick exactly 3 personality traits.")
    custom = str(form.get("custom_trait", "")).strip()[:40]
    off = [t for t in form.getlist("off_limits") if t in OFF_LIMITS_TOPICS]
    off_text = str(form.get("off_limits_text", "")).strip()[:100]
    roast = str(form.get("roast_level", "gentle"))
    if roast not in ("gentle", "medium", "savage"):
        roast = "gentle"
    return {
        "avatar": avatar, "traits": traits, "custom_trait": custom, "off_limits": off,
        "off_limits_text": off_text, "roast_level": roast, "share_allowed": form.get("share_allowed") == "on",
    }


def apply_character(m, data: dict[str, Any]) -> None:
    for k, v in data.items():
        setattr(m, k, v)
