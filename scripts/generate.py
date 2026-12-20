"""Run the episode pipeline on demand.

  python -m scripts.generate --group 1 --date 2026-12-14 [--note "..."] [--approve]
  python -m scripts.generate --group 1 --week --approve     # every day that has answers, in order
"""
from __future__ import annotations

import argparse
import sys
from datetime import date

from sqlalchemy import select

from app.db import SessionLocal
from app.llm.pipeline import generate_episode, update_memory
from app.models import DailyPrompt, Episode
from app.services.episodes import approve
from app.services.metrics import episode_cost
from app.timeutil import today_ist


def run(group: int, d: date, note: str, do_approve: bool) -> Episode:
    db = SessionLocal()
    try:
        print(f"→ generating group {group} for {d} ...", flush=True)
        ep = generate_episode(db, group, d, note)
        print(f"  status={ep.status} title={ep.title!r} cost=${episode_cost(db, ep.id):.4f}")
        if ep.status == "failed":
            print("  error:", (ep.error or "").splitlines()[0])
            return ep
        if ep.safety and not ep.safety.get("passed"):
            for v in ep.safety.get("violations", []):
                print(f"  ! panel {v.get('panel')} {v.get('rule')}: {v.get('explanation')}")
        for p in ep.panels:
            cap = p.data.get("caption")
            print(f"  [{p.idx + 1}] {p.data.get('scene')}" + (f" — {cap}" if cap else ""))
            for b in p.data.get("bubbles", []):
                print(f"      {b.get('speaker_member_id') or 'off-screen'}: {b.get('text')}")
        print(f"  cliffhanger: {ep.cliffhanger}")
        if do_approve and ep.status in ("draft", "needs_review"):
            approve(db, ep)
            update_memory(db, ep)
            print(f"  approved → {ep.status} (episode {ep.number}); memory updated")
        return ep
    finally:
        db.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--group", type=int, required=True)
    ap.add_argument("--date", type=str)
    ap.add_argument("--week", action="store_true", help="all past days with answers that have no approved episode")
    ap.add_argument("--note", default="")
    ap.add_argument("--approve", action="store_true", help="approve + update memory right away (demo/dev)")
    a = ap.parse_args()
    if a.week:
        db = SessionLocal()
        days = [dp.date for dp in db.scalars(select(DailyPrompt).where(DailyPrompt.group_id == a.group, DailyPrompt.date < today_ist()).order_by(DailyPrompt.date))]
        done = {e.date for e in db.scalars(select(Episode).where(Episode.group_id == a.group, Episode.status.in_(["approved", "published"])))}
        db.close()
        for d in days:
            if d not in done:
                run(a.group, d, a.note, a.approve)
        return
    if not a.date:
        sys.exit("give --date YYYY-MM-DD or --week")
    run(a.group, date.fromisoformat(a.date), a.note, a.approve)


if __name__ == "__main__":
    main()
