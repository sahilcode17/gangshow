"""Seed the prompt bank and a demo group: 5 characters, 7 days of realistic answers.

Usage: python -m scripts.seed [--reset-demo]
Then:  make generate GROUP=<id> DATE=<yyyy-mm-dd>   (or `make demo` to generate the whole week)
"""
from __future__ import annotations

import argparse
from datetime import timedelta

from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal
from app.models import Answer, DailyPrompt, Group, Membership, Prompt, User
from app.services.prompts import ensure_daily_prompt, load_bank
from app.timeutil import ist_dt, to_utc_naive, today_ist

DEMO_NAME = "The Koramangala Collective (demo)"

CAST = [
    dict(name="Arjun", avatar=dict(skin="wheat", hair_style="short", hair_colour="black", accessory="glasses", outfit="cobalt"),
         traits=["always late", "corporate slave", "chai addict"], custom_trait="says 'quick sync' unironically",
         off_limits=["dating"], off_limits_text="", roast="savage", share=True),
    dict(name="Meera", avatar=dict(skin="light", hair_style="bun", hair_colour="espresso", accessory="earrings", outfit="bubblegum"),
         traits=["the planner", "foodie", "overthinker"], custom_trait="has a spreadsheet for everything",
         off_limits=["family"], off_limits_text="", roast="medium", share=True),
    dict(name="Kabir", avatar=dict(skin="tan", hair_style="spiky", hair_colour="black", accessory="headphones", outfit="tomato"),
         traits=["gym rat", "chaos agent", "meme lord"], custom_trait="pre-workout is a personality",
         off_limits=["money"], off_limits_text="", roast="savage", share=False),
    dict(name="Zoya", avatar=dict(skin="brown", hair_style="long", hair_colour="violet", accessory="none", outfit="grape"),
         traits=["sleep-deprived", "night owl", "drama queen"], custom_trait="befriends street cats",
         off_limits=["body"], off_limits_text="my height", roast="medium", share=True),
    dict(name="Rohan", avatar=dict(skin="deep", hair_style="curly", hair_colour="espresso", accessory="beard", outfit="lime"),
         traits=["chill", "plant parent", "never replies"], custom_trait="talks to his monstera",
         off_limits=["work", "health"], off_limits_text="my old college", roast="gentle", share=True),
]

# 7 days, oldest first: (prompt, {name: answer or None for skip})
WEEK = [
    ("What annoyed you most today?", {
        "Arjun": "My 10am 'quick sync' was 74 minutes. At minute 40 someone said 'let's take this offline' and then did not take it offline.",
        "Meera": "Made a Google Sheet for Saturday brunch with 3 tabs. Kabir edited it and added a 4th tab called PROTEIN.",
        "Kabir": "Gym was closed for 'maintenance'. Did pushups in the parking lot. The security uncle gave me a thumbs up. Honestly a great day.",
        "Zoya": "Neighbour's pressure cooker whistled 7 times at 6am. I counted. I was awake for all 7.",
        "Rohan": None}),
    ("What did you eat today that you regret?", {
        "Arjun": "Third cold coffee by 4pm. My hands are now vibrating at a frequency only dogs can hear.",
        "Meera": "Ordered a 'light salad' that came with a side of fries. Ate the fries first to 'make space'.",
        "Kabir": None,
        "Zoya": "Maggi at 2am. Again. Packet said 2 minutes, I said bet, and fell asleep at minute 1.",
        "Rohan": "Tried the first chilli from my balcony plant. Cried. The plant won."}),
    ("Describe your day as a movie title.", {
        "Arjun": "Mission Impossible: Reaching Whitefield by 9",
        "Meera": "The Spreadsheet Strikes Back",
        "Kabir": "Fast & Furious 11: Leg Day",
        "Zoya": None,
        "Rohan": "Honey, I Shrunk the Monstera (it's drooping, please send help)"}),
    ("What did you overhear today?", {
        "Arjun": "Guy on the metro on speakerphone: 'Bro I'm 5 minutes away.' He was boarding at the first station.",
        "Meera": "Two aunties at the vegetable shop negotiating tomatoes like it was a hostage situation.",
        "Kabir": "Someone at the gym asked the trainer if he can 'skip legs but, like, ethically'.",
        "Zoya": "My flatmate telling her plant 'you're doing amazing sweetie' at 11pm. Rohan has started a movement.",
        "Rohan": "Delivery guy on the phone: 'Sir I'm at the gate. Which gate?' There is one gate."}),
    ("Rate your energy 1 to 10 and why.", {
        "Arjun": "3/10. Woke up at 7:58 for an 8:00 call. Brushed my teeth on mute.",
        "Meera": "8/10. Colour-coded my entire week. Did nothing in it yet, but it LOOKS beautiful.",
        "Kabir": "11/10. Pre-workout hit different. Accidentally jogged to the wrong cafe and stayed there.",
        "Zoya": "2/10. Slept 4 hours. Saw a cat on the wall and said 'same' out loud.",
        "Rohan": None}),
    ("What took way longer than it should have today?", {
        "Arjun": "Getting an auto to Indiranagar. Asked 6 autos. One said yes, then asked ME for directions.",
        "Meera": None,
        "Kabir": "Choosing a gym playlist. 40 minutes. The workout was 20.",
        "Zoya": "Getting out of bed. Started at 9, finished at 11:40, lots of thinking in between.",
        "Rohan": "Repotting the monstera. The monstera is fine now. I need repotting."}),
    ("Who was the main character in public today?", {
        "Arjun": "Guy on a scooter in Silk Board traffic doing a full video call with a ring light. Respect.",
        "Meera": "Me. Brought a cake to a meetup for no reason. 14 people now think it's my birthday. I have accepted this.",
        "Kabir": "A dog at Cubbon Park that refused to walk, and its owner carrying it like a sack of rice.",
        "Zoya": "The cat on my wall again. We nod at each other now. It's a relationship built on respect.",
        "Rohan": None}),
]


def seed(reset: bool = False) -> Group:
    db = SessionLocal()
    try:
        n = load_bank(db)
        print(f"prompt bank: {n} new prompts loaded")
        g = db.scalar(select(Group).where(Group.name == DEMO_NAME))
        if g and not reset:
            print(f"demo group already exists (id={g.id}); use --reset-demo to recreate it under a new id")
            return g
        if g and reset:
            g.name = f"{DEMO_NAME} [old {g.id}]"
            g.status = "paused"
            db.commit()
        today = today_ist()
        start = today - timedelta(days=len(WEEK))
        g = Group(name=DEMO_NAME, language="english", season_start_date=start, season_length_days=settings.season_length_days,
                  created_at=to_utc_naive(ist_dt(start - timedelta(days=1), 12)))
        db.add(g)
        db.flush()
        members: dict[str, Membership] = {}
        for c in CAST:
            u = User()
            db.add(u)
            db.flush()
            m = Membership(user_id=u.id, group_id=g.id, display_name=c["name"], status="active", age_confirmed=True,
                           consent_at=to_utc_naive(ist_dt(start - timedelta(days=1), 13)), joined_at=to_utc_naive(ist_dt(start - timedelta(days=1), 13)),
                           character_done=True, avatar=c["avatar"], traits=c["traits"], custom_trait=c["custom_trait"],
                           off_limits=c["off_limits"], off_limits_text=c["off_limits_text"], roast_level=c["roast"], share_allowed=c["share"])
            db.add(m)
            members[c["name"]] = m
        db.flush()
        prompts = {p.text: p for p in db.scalars(select(Prompt))}
        for i, (ptext, answers) in enumerate(WEEK):
            d = start + timedelta(days=i)
            p = prompts.get(ptext) or Prompt(text=ptext)
            if p.id is None:
                db.add(p)
                db.flush()
            dp = DailyPrompt(group_id=g.id, date=d, prompt_id=p.id)
            db.add(dp)
            db.flush()
            for name, text in answers.items():
                if text:
                    t = to_utc_naive(ist_dt(d, 21, 5 * (len(name))))
                    db.add(Answer(daily_prompt_id=dp.id, membership_id=members[name].id, text=text, created_at=t, updated_at=t))
        db.commit()
        ensure_daily_prompt(db, g, today)
        print(f"\nDemo group created: id={g.id}  '{g.name}'")
        print(f"Answer days: {start} .. {today - timedelta(days=1)}")
        print(f"Admin:   {settings.base_url}/admin/groups/{g.id}")
        print(f"Invite:  {settings.base_url}/join/{g.invite_token}")
        for name, m in members.items():
            print(f"  {name:6s} {settings.base_url}/m/{m.user.token}")
        print(f"\nGenerate one day:  make generate GROUP={g.id} DATE={start}")
        print(f"Generate the week: make demo")
        return g
    finally:
        db.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset-demo", action="store_true")
    seed(ap.parse_args().reset_demo)
