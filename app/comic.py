"""Turns stored panel JSON into a view model for templates/partials/panel.html."""
from __future__ import annotations

from functools import lru_cache
from typing import Any, Callable

from markupsafe import Markup

from .avatar import render_avatar_svg
from .config import BASE_DIR

BACKGROUNDS: dict[str, str] = {
    "office": "open-plan office: desk, laptop, sad mug, growth chart",
    "cafe": "cosy cafe with menu board and coffee cups",
    "home_kitchen": "home kitchen: stove, pressure cooker, tiles",
    "bedroom": "bedroom at night: bed, window with stars",
    "street": "city street with buildings and a chai stall",
    "metro": "inside a metro coach, grab handles, station sign",
    "traffic_jam": "traffic jam, cars bumper to bumper, honking",
    "gym": "gym with motivational poster and dumbbells",
    "park": "sunny park with trees and a bench",
    "restaurant": "fancy-ish restaurant with plates and warm lamps",
    "mysterious_void": "dramatic purple void for mysteries, dreams, flashbacks and cliffhangers",
    "rooftop_night": "rooftop at night with fairy lights and city skyline",
}
BG_DIR = BASE_DIR / "backgrounds"

SPREAD = {1: (0.5, 0.5), 2: (0.3, 0.7), 3: (0.2, 0.8), 4: (0.15, 0.85)}
POS_X = {"left": 0.3, "center": 0.5, "right": 0.7}
POS_ORDER = {"left": 0, "center": 1, "right": 2}


@lru_cache(maxsize=32)
def background_svg(scene: str) -> Markup:
    if scene not in BACKGROUNDS:
        scene = "mysterious_void"
    svg = (BG_DIR / f"{scene}.svg").read_text()
    return Markup(svg.replace("<svg ", '<svg class="panel-bg" aria-hidden="true" ', 1))


class MemberInfo:
    """What the renderer needs to know about a cast member."""

    def __init__(self, id: int, name: str, avatar: dict | None, deleted: bool = False, share_allowed: bool = False):
        self.id = id
        self.name = name
        self.avatar = avatar
        self.deleted = deleted
        self.share_allowed = share_allowed


def build_panel_view(
    data: dict[str, Any],
    members: dict[int, MemberInfo],
    photo_url: Callable[[int], str | None] | None = None,
) -> dict[str, Any]:
    chars_in = [c for c in data.get("characters", [])][:4]
    bubbles_in = data.get("bubbles", [])[:3]
    n = len(chars_in)
    hf = {0: 0.66, 1: 0.62, 2: 0.55, 3: 0.5}.get(len(bubbles_in), 0.5)
    if n >= 4:
        hf = min(hf, 0.5)
    width_pct = hf * 0.875 * 100

    order = sorted(range(n), key=lambda i: (POS_ORDER.get(chars_in[i].get("position", "center"), 1), i))
    xs: dict[int, float] = {}
    if n == 1:
        xs[0] = POS_X.get(chars_in[0].get("position", "center"), 0.5)
    elif n > 1:
        a, b = SPREAD[n]
        for rank, i in enumerate(order):
            xs[i] = a + (b - a) * rank / (n - 1)

    characters = []
    x_by_member: dict[int, float] = {}
    for i, c in enumerate(chars_in):
        mid = c.get("member_id")
        info = members.get(mid) if mid is not None else None
        x = xs.get(i, 0.5)
        facing = c.get("facing") or ("right" if x < 0.5 else "left")
        placeholder = info is None or info.deleted
        svg = render_avatar_svg(
            info.avatar if info else None,
            expression=c.get("expression", "neutral"),
            pose=c.get("pose", "standing"),
            facing=facing,
            placeholder=placeholder,
            title=None if placeholder else info.name,
        )
        name = "???" if placeholder else info.name
        characters.append({"svg": svg, "left": round(x * 100, 1), "width": round(width_pct, 1), "name": name})
        if mid is not None:
            x_by_member[mid] = x

    bubbles = []
    for b in bubbles_in:
        sid = b.get("speaker_member_id")
        x = x_by_member.get(sid) if sid is not None else None
        if x is None:
            align, tail = "center", None
        elif x < 0.42:
            align, tail = "left", "left"
        elif x > 0.58:
            align, tail = "right", "right"
        else:
            align, tail = "center", "center"
        info = members.get(sid) if sid is not None else None
        bubbles.append(
            {
                "text": b.get("text", ""),
                "kind": b.get("kind", "speech") if x is not None else "offscreen",
                "align": align,
                "tail": tail,
                "speaker": ("???" if (info and info.deleted) else info.name) if info else "",
            }
        )

    photo = None
    if data.get("photo_answer_id") and photo_url:
        url = photo_url(int(data["photo_answer_id"]))
        if url:
            photo = {"url": url, "caption": data.get("photo_caption", "")}

    return {
        "bg": background_svg(data.get("scene", "mysterious_void")),
        "scene": data.get("scene", ""),
        "caption": data.get("caption") or "",
        "characters": characters,
        "bubbles": bubbles,
        "photo": photo,
        "sfx": data.get("sfx") or "",
    }


def effective_roast_level(member_ids: set[int] | list[int], roast_by_member: dict[int, str]) -> str:
    """The lowest roast level of anyone present in a panel applies."""
    rank = {"gentle": 0, "medium": 1, "savage": 2}
    levels = [roast_by_member.get(m, "gentle") for m in member_ids]
    if not levels:
        return "gentle"
    return min(levels, key=lambda lvl: rank.get(lvl, 0))
