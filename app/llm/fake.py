"""Offline stand-in for the LLM (LLM_MODE=fake). Produces valid, simple episodes
from the context so the whole app can be exercised without an API key.
It is NOT meant to be funny; real episodes come from the Anthropic backend."""
from __future__ import annotations

import json
import re

from .client import LLMResult

EXPR = ["shocked", "smug", "laughing", "angry", "happy", "sleepy", "sad", "neutral"]
SCENES = ["street", "office", "cafe", "metro", "home_kitchen", "park"]


def _block(text: str, tag: str):
    m = re.search(rf"<{tag}[^>]*>\s*(.*?)\s*</{tag}>", text, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except json.JSONDecodeError:
        return None


def _cut(s: str, n: int = 88) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


class FakeBackend:
    def complete(self, step: str, system: str, user: str) -> LLMResult:
        fn = getattr(self, f"_{step}", None)
        if fn is None:
            raise RuntimeError(f"fake backend has no handler for step {step}")
        out = fn(user)
        text = json.dumps(out, ensure_ascii=False)
        return LLMResult(text, input_tokens=len(system + user) // 4, output_tokens=len(text) // 4, model="fake")

    # -------------------------------------------------- planner
    def _planner(self, user: str) -> dict:
        ctx = _block(user, "context")
        cast = ctx["cast"]
        answers = ctx["answers"]
        main = answers[0]["member_id"] if answers else None
        ids = [c["member_id"] for c in cast]
        beats = []
        for i in range(4):
            chars = ids[i % len(ids): i % len(ids) + 2] or ids[:1]
            beats.append({"panel": i + 1, "what_happens": f"Beat {i + 1}", "characters": chars, "joke": "a joke"})
        return {
            "title": f"The {ctx['weekday']} Situation",
            "main_member_id": main,
            "main_plot": "Someone's day spirals; the gang reacts.",
            "returning_gag": None,
            "skipped_members_treatment": "mystery" if ctx["skipped"] else None,
            "beats": beats,
            "cliffhanger": "Something is buzzing in the group chat...",
            "next_week_directions": (["The gang plans a trip that will never happen", "A mysterious new neighbour"] if ctx["propose_directions"] else None),
        }

    # -------------------------------------------------- writer
    def _writer(self, user: str) -> dict:
        ctx = _block(user, "context")
        cast = ctx["cast"]
        by_id = {c["member_id"]: c for c in cast}
        answers = ctx["answers"] or []
        ids = [c["member_id"] for c in cast]
        panels = []
        for i, a in enumerate(answers[:3]):
            other = next((m for m in ids if m != a["member_id"]), None)
            chars = [{"member_id": a["member_id"], "expression": EXPR[i % 4], "pose": ["pointing", "standing", "facepalm"][i % 3], "position": "left"}]
            bubbles = [{"speaker_member_id": a["member_id"], "text": _cut(a["answer"] or "...", 88), "kind": "speech"}]
            if other is not None:
                chars.append({"member_id": other, "expression": "laughing", "pose": "standing", "position": "right"})
                bubbles.append({"speaker_member_id": other, "text": f"{by_id[a['member_id']]['name']}, this is your villain origin story.", "kind": "speech"})
            panels.append({
                "scene": SCENES[i % len(SCENES)], "characters": chars, "bubbles": bubbles,
                "caption": f"Meanwhile, {by_id[a['member_id']]['name']}..." if i == 0 else None,
                "photo_answer_id": a["photo"]["answer_id"] if a.get("photo") else None, "sfx": None,
            })
        while len(panels) < 3:
            m = ids[len(panels) % len(ids)]
            panels.append({"scene": "cafe", "characters": [{"member_id": m, "expression": "sleepy", "pose": "standing", "position": "center"}],
                           "bubbles": [{"speaker_member_id": m, "text": "Quiet day. Suspiciously quiet.", "kind": "thought"}],
                           "caption": None, "photo_answer_id": None, "sfx": None})
        skipped = ctx.get("skipped") or []
        cap = f"Meanwhile, nobody has seen {skipped[0]['name']} all day." if skipped else "Meanwhile, in the group chat..."
        panels.append({"scene": "mysterious_void", "characters": [], "caption": cap,
                       "bubbles": [{"speaker_member_id": None, "text": "Guys. Check the group chat. Now.", "kind": "speech"}],
                       "photo_answer_id": None, "sfx": "BZZT"})
        return {"title": f"The {ctx['weekday']} Situation", "panels": panels, "cliffhanger": "What is in the group chat?"}

    _writer_rewrite = _writer

    def _panel_rewrite(self, user: str) -> dict:
        ctx = _block(user, "context")
        m = ctx["cast"][0]["member_id"]
        return {"panel": {"scene": "rooftop_night", "characters": [{"member_id": m, "expression": "smug", "pose": "pointing", "position": "center"}],
                          "bubbles": [{"speaker_member_id": m, "text": "Plot twist: I was the main character all along.", "kind": "speech"}],
                          "caption": "Later that night...", "photo_answer_id": None, "sfx": None}}

    # -------------------------------------------------- safety
    def _safety(self, user: str) -> dict:
        return {"passed": True, "violations": []}

    # -------------------------------------------------- memory
    def _memory(self, user: str) -> dict:
        ep = _block(user, "final_episode") or {}
        cast = _block(user, "cast") or []
        mem = _block(user, "current_memory") or {}
        gags = mem.get("running_gags") or []
        if not gags and cast:
            gags = [{"key": "group_chat_chaos", "description": "The group chat always explodes at the worst time.",
                     "member_ids": [c["member_id"] for c in cast], "times_used": 1, "last_used_episode": None}]
        else:
            for g in gags:
                g["times_used"] = g.get("times_used", 1) + 1
        return {
            "episode_summary": f"The gang survived '{ep.get('title', 'another day')}'. Chaos ensued. The group chat lit up.",
            "running_gags": gags[:10],
            "character_notes": [{"member_id": c["member_id"], "notes": [f"{c['name']} is the {(c['traits'] or ['mysterious one'])[0]} of the group."]} for c in cast],
            "season_arc": {"premise": "The gang tries to have one normal week.", "stage": "still trying", "progress": ["Another day, another disaster."]},
            "gags_used": [g["key"] for g in gags[:1]],
        }
