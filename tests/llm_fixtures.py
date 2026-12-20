"""Valid (and deliberately invalid) LLM outputs for tests."""


def planner(ids, directions=None):
    return {
        "title": "The Quick Sync", "main_member_id": ids[0], "main_plot": "A meeting eats the day.",
        "returning_gag": None, "skipped_members_treatment": None,
        "beats": [{"panel": i + 1, "what_happens": f"beat {i + 1}", "characters": ids[:2], "joke": "joke"} for i in range(4)],
        "cliffhanger": "Who scheduled the next sync?", "next_week_directions": directions,
    }


def panel(a, b=None, text="Who moves a 9am call to 8:30?!", scene="cafe", caption=None):
    chars = [{"member_id": a, "expression": "shocked", "pose": "pointing", "position": "left"}]
    bubbles = [{"speaker_member_id": a, "text": text, "kind": "speech"}]
    if b is not None:
        chars.append({"member_id": b, "expression": "laughing", "pose": "standing", "position": "right"})
        bubbles.append({"speaker_member_id": b, "text": "Classic.", "kind": "speech"})
    return {"scene": scene, "characters": chars, "bubbles": bubbles, "caption": caption, "photo_answer_id": None, "sfx": None}


def writer(ids, bad_panel=None):
    panels = [panel(ids[0], ids[1]), panel(ids[1], ids[0], "Brunch plan v14 is live."),
              panel(ids[0], None, "Network issue. Very bad network."),
              {"scene": "mysterious_void", "characters": [], "bubbles": [{"speaker_member_id": None, "text": "Check the group chat.", "kind": "speech"}],
               "caption": "Meanwhile...", "photo_answer_id": None, "sfx": None}]
    if bad_panel is not None:
        panels[1] = bad_panel
    return {"title": "The Quick Sync", "panels": panels, "cliffhanger": "Who scheduled the next sync?"}


SAFE = {"passed": True, "violations": []}


def unsafe(panel_no, member_id, rule="off_limits"):
    return {"passed": False, "violations": [{"panel": panel_no, "rule": rule, "member_id": member_id, "explanation": "touches off-limits"}]}


def memory(ids):
    return {
        "episode_summary": "Arjun lost a day to a meeting. Meera planned brunch. Nobody voted.",
        "running_gags": [{"key": "network_issue", "description": "Arjun's network issue excuse", "member_ids": [ids[0]], "times_used": 1, "last_used_episode": 1}],
        "character_notes": [{"member_id": i, "notes": ["loves chai"]} for i in ids],
        "season_arc": {"premise": "One normal week", "stage": "day 1", "progress": ["it began"]},
        "gags_used": ["network_issue"],
    }
