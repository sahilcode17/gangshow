from __future__ import annotations

from datetime import date, timedelta

from ..models import Group


def season_day(group: Group, d: date) -> int:
    start = group.season_start_date or d
    return (d - start).days + 1


def ensure_season(group: Group, d: date) -> None:
    """Start the season on first use; roll to the next season after the finale day."""
    if group.season_start_date is None:
        group.season_start_date = d
        return
    if season_day(group, d) > group.season_length_days:
        group.season_number += 1
        group.season_start_date = d


def is_finale(group: Group, d: date) -> bool:
    return season_day(group, d) == group.season_length_days


def season_end(group: Group) -> date | None:
    if not group.season_start_date:
        return None
    return group.season_start_date + timedelta(days=group.season_length_days - 1)
