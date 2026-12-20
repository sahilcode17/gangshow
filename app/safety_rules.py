"""Deterministic safety checks that run alongside the LLM safety reviewer.

They can only ADD violations, never clear them. Keyword lists are deliberately
conservative (they may over-flag; the admin resolves those in review)."""
from __future__ import annotations

import re
from typing import Any, Iterable

OFF_LIMITS_TOPICS: dict[str, str] = {
    "family": "Family",
    "health": "Health",
    "dating": "Exes and dating",
    "money": "Money",
    "work": "Work",
    "religion": "Religion",
    "body": "Body and appearance",
}

TOPIC_KEYWORDS: dict[str, list[str]] = {
    "family": ["family", "mom", "mum", "mummy", "mother", "dad", "daddy", "father", "papa", "parents", "parent",
               "sister", "brother", "bhai sahab", "didi", "uncle", "aunty", "auntie", "aunt", "cousin", "in-laws",
               "relatives", "gharwale", "ghar wale", "maa", "mummyji", "papaji", "grandma", "grandpa", "nani", "dadi"],
    "health": ["hospital", "doctor", "sick", "illness", "disease", "medicine", "meds", "therapy", "therapist",
               "depression", "depressed", "anxiety", "diagnosis", "surgery", "injury", "injured", "fever", "covid",
               "mental health", "clinic", "allergy", "migraine", "bimaar"],
    "dating": ["ex", "exes", "girlfriend", "boyfriend", "gf", "bf", "dating", "tinder", "bumble", "hinge", "crush",
               "breakup", "break-up", "situationship", "valentine", "romance", "romantic", "kiss", "flirt",
               "flirting", "shaadi", "rishta", "proposal", "date night"],
    "money": ["money", "salary", "broke", "loan", "emi", "debt", "rent", "paisa", "paise", "rupees", "rs",
              "bank", "credit card", "payday", "budget", "expensive", "kharcha", "udhaar", "lakh", "crore", "₹"],
    "work": ["office", "boss", "manager", "meeting", "job", "work", "working", "colleague", "colleagues",
             "deadline", "appraisal", "standup", "stand-up", "client", "corporate", "hr", "promotion", "layoff",
             "laid off", "wfh", "sync", "zoom call", "teams call", "sprint"],
    "religion": ["god", "temple", "mandir", "mosque", "masjid", "church", "gurudwara", "pray", "prayer",
                 "religion", "religious", "puja", "pooja", "namaz", "bhagwan", "allah", "jesus", "pandit"],
    "body": ["fat", "thin", "skinny", "weight", "overweight", "bald", "baldness", "ugly", "pimple", "pimples",
             "acne", "belly", "tummy", "hairline", "chubby", "moti", "mota", "height", "dark-skinned", "fair skin",
             "nose", "teeth"],
}

HARD_KEYWORDS = ["suicide", "self-harm", "self harm", "kill himself", "kill herself", "kill yourself",
                 "rape", "sexy", "sex", "nude", "naked", "caste", "cocaine", "weed", "ganja", "drunk driving",
                 "porn", "slut", "retard"]


def _compile(words: Iterable[str]) -> re.Pattern:
    parts = [re.escape(w.strip().lower()) for w in words if w and w.strip()]
    if not parts:
        return re.compile(r"(?!x)x")
    return re.compile(r"(?<![\w])(" + "|".join(sorted(parts, key=len, reverse=True)) + r")(?![\w])", re.IGNORECASE)


_TOPIC_RE = {k: _compile(v) for k, v in TOPIC_KEYWORDS.items()}
_HARD_RE = _compile(HARD_KEYWORDS)


def free_text_terms(text: str) -> list[str]:
    """Member's free-text off-limits ("my ex Rohan, cricket") -> ['my ex rohan', 'rohan', 'cricket']."""
    terms: list[str] = []
    for chunk in re.split(r"[,;/\n]|\band\b", text or ""):
        c = chunk.strip().lower()
        if len(c) >= 3:
            terms.append(c)
            for w in c.split():
                if len(w) >= 4 and w not in {"about", "anything", "stuff", "things", "please", "don't", "dont", "with", "talk", "jokes"}:
                    terms.append(w)
    return list(dict.fromkeys(terms))


def off_limits_matches(text: str, topics: list[str], free_text: str = "") -> list[tuple[str, str]]:
    """Return (topic, matched word) pairs found in text."""
    hits = []
    for t in topics:
        rx = _TOPIC_RE.get(t)
        if rx:
            m = rx.search(text)
            if m:
                hits.append((t, m.group(0)))
    terms = free_text_terms(free_text)
    if terms:
        m = _compile(terms).search(text)
        if m:
            hits.append(("custom", m.group(0)))
    return hits


def panel_text(panel: dict[str, Any]) -> str:
    bits = [panel.get("caption") or "", panel.get("sfx") or "", panel.get("photo_caption") or ""]
    bits += [b.get("text", "") for b in panel.get("bubbles", [])]
    return "\n".join(bits)


def members_involved(panel: dict[str, Any], names: dict[int, str]) -> set[int]:
    """Members present, speaking, or mentioned by name in a panel."""
    ids = {c["member_id"] for c in panel.get("characters", []) if c.get("member_id") is not None}
    ids |= {b["speaker_member_id"] for b in panel.get("bubbles", []) if b.get("speaker_member_id") is not None}
    text = panel_text(panel)
    for mid, name in names.items():
        if name and re.search(r"(?<![\w])" + re.escape(name) + r"(?![\w])", text, re.IGNORECASE):
            ids.add(mid)
    return ids


def rule_violations(panels: list[dict[str, Any]], cast: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """cast items: {member_id, name, off_limits: [...], off_limits_text: str}"""
    names = {c["member_id"]: c["name"] for c in cast}
    by_id = {c["member_id"]: c for c in cast}
    out: list[dict[str, Any]] = []
    for i, p in enumerate(panels, start=1):
        text = panel_text(p)
        for mid in members_involved(p, names):
            c = by_id.get(mid)
            if not c:
                continue
            for topic, word in off_limits_matches(text, c.get("off_limits", []), c.get("off_limits_text", "")):
                label = OFF_LIMITS_TOPICS.get(topic, "their own off-limits list")
                out.append({
                    "panel": i, "rule": "off_limits", "member_id": mid,
                    "explanation": f"'{word}' touches {c['name']}'s off-limits topic ({label}) in a panel they are part of.",
                    "source": "rules",
                })
        m = _HARD_RE.search(text)
        if m:
            out.append({"panel": i, "rule": "real_world_harm", "member_id": None,
                        "explanation": f"contains a hard-blocked word: '{m.group(0)}'", "source": "rules"})
    return out


def note_is_safe(note: str, topics: list[str], free_text: str) -> bool:
    return not off_limits_matches(note, topics, free_text) and not _HARD_RE.search(note)
