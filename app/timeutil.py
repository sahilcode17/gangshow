"""Timezone helpers. Everything user-facing is Asia/Kolkata. DB stores naive UTC."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from .config import TZ_NAME, settings

IST = ZoneInfo(TZ_NAME)

_override_now: datetime | None = None  # for tests


def set_now(dt: datetime | None) -> None:
    """Test hook: freeze 'now' (aware datetime)."""
    global _override_now
    _override_now = dt


def now_ist() -> datetime:
    if _override_now is not None:
        return _override_now.astimezone(IST)
    return datetime.now(IST)


def utcnow() -> datetime:
    """Naive UTC, for DB columns."""
    return now_ist().astimezone(timezone.utc).replace(tzinfo=None)


def today_ist() -> date:
    return now_ist().date()


def ist_dt(d: date, h: int, m: int = 0) -> datetime:
    return datetime.combine(d, time(h, m), tzinfo=IST)


def to_utc_naive(dt: datetime) -> datetime:
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def from_utc_naive(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc).astimezone(IST)


def prompt_window(d: date) -> tuple[datetime, datetime]:
    ch, cm = settings.prompt_close
    return ist_dt(d, settings.prompt_open_hour), ist_dt(d, ch, cm)


def prompt_is_open(d: date) -> bool:
    if settings.dev_always_open:
        return d == today_ist()
    start, end = prompt_window(d)
    return start <= now_ist() < end


def publish_at_for(episode_date: date) -> datetime:
    """Episode for answers of day D publishes at 08:00 IST on D+1."""
    return ist_dt(episode_date + timedelta(days=1), settings.publish_hour)


def fmt_ist(dt: datetime | None, fmt: str = "%d %b, %H:%M") -> str:
    d = from_utc_naive(dt)
    return d.strftime(fmt) if d else ""
