"""SVG character rendering.

Characters are composed from small SVG fragments in app/avatar_parts/.
Each fragment is a Jinja template that can use these colour variables:
  skin, skin_shade, hair, outfit, outfit_shade, accent, accent_shade, pants, ol (outline)
To restyle, replace the fragment files (same names, same 224x320 canvas,
drawn facing right). Missing fragments render as nothing.
"""
from __future__ import annotations

import hashlib
from functools import lru_cache
from typing import Any

from jinja2 import Environment, FileSystemLoader, TemplateNotFound
from markupsafe import Markup

from .config import BASE_DIR

PARTS_DIR = BASE_DIR / "avatar_parts"
_env = Environment(loader=FileSystemLoader(str(PARTS_DIR)), autoescape=False)

OUTLINE = "#231c2e"

SKIN_TONES = {
    "porcelain": "#FFE3CC",
    "light": "#F7CBA4",
    "wheat": "#E3AB7B",
    "tan": "#C98B5B",
    "brown": "#9C6440",
    "deep": "#6A4128",
}
HAIR_STYLES = ["short", "spiky", "curly", "long", "bun", "buzz"]
HAIR_COLOURS = {
    "black": "#211b1f",
    "espresso": "#4a2f22",
    "chestnut": "#80492a",
    "ginger": "#c65a2e",
    "blonde": "#e8bf5e",
    "violet": "#7d5bd0",
}
ACCESSORIES = ["none", "glasses", "cap", "headphones", "earrings", "beard"]
OUTFIT_COLOURS = {
    "tomato": "#E4572E",
    "mango": "#F3A712",
    "lime": "#7BC950",
    "teal": "#22B5BF",
    "cobalt": "#3E6FD8",
    "grape": "#8E5BD6",
    "bubblegum": "#EF6FA6",
    "charcoal": "#4B4860",
}
EXPRESSIONS = ["neutral", "happy", "laughing", "angry", "shocked", "sad", "smug", "sleepy"]
POSES = ["standing", "pointing", "facepalm"]

DEFAULT_AVATAR = {
    "skin": "light",
    "hair_style": "short",
    "hair_colour": "black",
    "accessory": "none",
    "outfit": "cobalt",
}


def _shade(hex_colour: str, factor: float = 0.78) -> str:
    h = hex_colour.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) for i in (0, 2, 4))
    return "#{:02x}{:02x}{:02x}".format(int(r * factor), int(g * factor), int(b * factor))


def normalize_avatar(raw: dict[str, Any] | None) -> dict[str, str]:
    raw = raw or {}
    out = dict(DEFAULT_AVATAR)
    if raw.get("skin") in SKIN_TONES:
        out["skin"] = raw["skin"]
    if raw.get("hair_style") in HAIR_STYLES:
        out["hair_style"] = raw["hair_style"]
    if raw.get("hair_colour") in HAIR_COLOURS:
        out["hair_colour"] = raw["hair_colour"]
    if raw.get("accessory") in ACCESSORIES:
        out["accessory"] = raw["accessory"]
    if raw.get("outfit") in OUTFIT_COLOURS:
        out["outfit"] = raw["outfit"]
    return out


def random_avatar(seed: str) -> dict[str, str]:
    h = hashlib.sha256(seed.encode()).digest()
    return {
        "skin": list(SKIN_TONES)[h[0] % 6],
        "hair_style": HAIR_STYLES[h[1] % 6],
        "hair_colour": list(HAIR_COLOURS)[h[2] % 6],
        "accessory": ACCESSORIES[h[3] % 6],
        "outfit": list(OUTFIT_COLOURS)[h[4] % 8],
    }


def _colours(av: dict[str, str]) -> dict[str, str]:
    outfit = OUTFIT_COLOURS[av["outfit"]]
    # accent: a contrasting colour for caps/headphones, picked from the outfit list
    names = list(OUTFIT_COLOURS)
    accent = OUTFIT_COLOURS[names[(names.index(av["outfit"]) + 3) % len(names)]]
    skin = SKIN_TONES[av["skin"]]
    return {
        "skin": skin,
        "skin_shade": _shade(skin, 0.86),
        "hair": HAIR_COLOURS[av["hair_colour"]],
        "outfit": outfit,
        "outfit_shade": _shade(outfit, 0.8),
        "accent": accent,
        "accent_shade": _shade(accent, 0.78),
        "pants": "#34304c",
        "ol": OUTLINE,
    }


@lru_cache(maxsize=512)
def _part(name: str, colours_key: tuple) -> str:
    try:
        tpl = _env.get_template(f"{name}.svg")
    except TemplateNotFound:
        return ""
    return tpl.render(**dict(colours_key))


def render_avatar_svg(
    avatar: dict[str, Any] | None,
    expression: str = "neutral",
    pose: str = "standing",
    facing: str = "right",
    placeholder: bool = False,
    css_class: str = "avatar",
    title: str | None = None,
) -> Markup:
    """Return a complete <svg> for one character."""
    vb = "-12 0 224 320"
    if placeholder:
        body = _part("placeholder", ())
        return Markup(f'<svg class="{css_class} is-placeholder" viewBox="{vb}" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="former member">{body}</svg>')
    av = normalize_avatar(avatar)
    expression = expression if expression in EXPRESSIONS else "neutral"
    pose = pose if pose in POSES else "standing"
    ck = tuple(sorted(_colours(av).items()))
    p = lambda n: _part(n, ck)  # noqa: E731
    acc = av["accessory"]
    style = av["hair_style"]
    inner = [
        p(f"hair_back_{style}"),
        p(f"body_{pose}"),
        p("head"),
        '<g transform="translate(4,0)">',
        p("cheeks"),
        p(f"eyes_{expression}"),
        p(f"brows_{expression}"),
        p("acc_beard") if acc == "beard" else "",
        p(f"mouth_{expression}"),
        p("acc_glasses") if acc == "glasses" else "",
        "</g>",
        p(f"hair_front_{style}"),
        p(f"acc_{acc}") if acc in ("cap", "headphones", "earrings") else "",
        p(f"front_{pose}"),
    ]
    mirror = ' transform="translate(200,0) scale(-1,1)"' if facing == "left" else ""
    extra = p(f"extra_{expression}")
    label = f' aria-label="{title}"' if title else ""
    return Markup(
        f'<svg class="{css_class}" viewBox="{vb}" xmlns="http://www.w3.org/2000/svg" role="img"{label}>'
        f'<g{mirror}>{"".join(inner)}</g>{extra}</svg>'
    )
