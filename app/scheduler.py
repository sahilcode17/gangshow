"""APScheduler jobs, all in Asia/Kolkata. Runs inside the single app process.

- 16:55 ensure every active group has today's prompt (also created lazily on page view)
- 01:00 generate drafts for yesterday's answers, one group at a time
- 08:00 publish approved episodes (and every 5 minutes catch up anything due)
- hourly close Sunday votes from previous days
Job errors are caught and logged; they never take the app down.
"""
from __future__ import annotations

import logging
import threading
from datetime import timedelta

from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy import func, select

from .config import TZ_NAME, settings
from .db import SessionLocal
from .models import Answer, DailyPrompt, Episode, Group
from .timeutil import today_ist, utcnow

log = logging.getLogger("gangshow.scheduler")
_sched: BackgroundScheduler | None = None
_gen_lock = threading.Lock()


def job_prompts() -> None:
    from .services.prompts import ensure_daily_prompt

    with SessionLocal() as db:
        for g in db.scalars(select(Group).where(Group.status == "active")):
            try:
                ensure_daily_prompt(db, g, today_ist())
            except Exception:  # noqa: BLE001
                log.exception("prompt for group %s failed", g.id)
                db.rollback()


def job_generate(only_missing: bool = True) -> None:
    """Generate drafts for yesterday (IST) for every active group, one at a time."""
    from .llm.pipeline import generate_episode

    if not _gen_lock.acquire(blocking=False):
        log.info("generation already running; skipping")
        return
    try:
        d = today_ist() - timedelta(days=1)
        with SessionLocal() as db:
            group_ids = list(db.scalars(select(Group.id).where(Group.status == "active").order_by(Group.id)))
        for gid in group_ids:
            with SessionLocal() as db:
                try:
                    ep = db.scalar(select(Episode).where(Episode.group_id == gid, Episode.date == d))
                    if only_missing and ep and ep.status not in ("failed",):
                        continue
                    if ep and ep.status == "failed" and (ep.updated_at and utcnow() - ep.updated_at < timedelta(minutes=50)):
                        continue  # failed very recently; admin will look at it
                    answered = db.scalar(
                        select(func.count()).select_from(Answer).join(DailyPrompt)
                        .where(DailyPrompt.group_id == gid, DailyPrompt.date == d)
                    )
                    if not answered:
                        log.info("group %s: nobody answered on %s, no episode", gid, d)
                        continue
                    generate_episode(db, gid, d)
                except Exception as exc:  # noqa: BLE001 - never crash the scheduler
                    log.exception("nightly generation crashed for group %s", gid)
                    db.rollback()
                    g = db.get(Group, gid)
                    if g:
                        g.last_error, g.last_error_at = f"{d}: {exc}"[:2000], utcnow()
                        db.commit()
    finally:
        _gen_lock.release()


def job_publish() -> None:
    from .services.episodes import publish_due

    with SessionLocal() as db:
        try:
            n = publish_due(db)
            if n:
                log.info("published %s episodes", n)
        except Exception:  # noqa: BLE001
            log.exception("publish job failed")


def job_votes() -> None:
    from .services.votes import close_due_votes

    with SessionLocal() as db:
        try:
            close_due_votes(db)
            db.commit()
        except Exception:  # noqa: BLE001
            log.exception("vote job failed")


def start() -> None:
    global _sched
    if _sched is not None:
        return
    s = BackgroundScheduler(timezone=TZ_NAME, job_defaults={"coalesce": True, "misfire_grace_time": 3 * 3600, "max_instances": 1})
    s.add_job(job_prompts, "cron", hour=settings.prompt_open_hour - 1, minute=55, id="prompts")
    s.add_job(job_generate, "cron", hour=settings.generate_hour, minute=0, id="generate")
    # retry window: groups that failed or were missed get another go before morning
    s.add_job(job_generate, "cron", hour="2-6", minute=30, id="generate_retry")
    s.add_job(job_publish, "cron", hour=settings.publish_hour, minute=0, id="publish")
    s.add_job(job_publish, "interval", minutes=5, id="publish_catchup")
    s.add_job(job_votes, "cron", minute=5, id="votes")
    s.start()
    _sched = s
    log.info("scheduler started (%s)", TZ_NAME)
    threading.Thread(target=job_prompts, daemon=True).start()


def shutdown() -> None:
    global _sched
    if _sched:
        _sched.shutdown(wait=False)
        _sched = None


def run_in_background(fn, *args, **kwargs) -> threading.Thread:
    """Run fn(db, *args) in a thread with its own DB session (admin-triggered LLM work)."""

    def _run():
        with SessionLocal() as db:
            try:
                fn(db, *args, **kwargs)
            except Exception:  # noqa: BLE001
                log.exception("background job %s failed", getattr(fn, "__name__", fn))
                db.rollback()

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return t
