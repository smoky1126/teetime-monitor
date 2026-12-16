from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import List, Set, Tuple

from .config import BookingRules, ScheduleConfig
from .models import HKT, iso_week_key, time_to_minutes


def candidate_play_dates(
    today_hkt: date,
    rules: BookingRules,
    booked_weeks: Set[str],
    include_today: bool = False,
) -> List[date]:
    """Return eligible upcoming dates within the rolling advance window."""
    start_offset = 0 if include_today else 1
    excluded = set(rules.exclude_dates)
    priority_map = {wd: idx for idx, wd in enumerate(rules.weekday_priority)}

    candidates: List[date] = []
    for offset in range(start_offset, rules.advance_days + 1):
        d = today_hkt + timedelta(days=offset)
        if d.weekday() not in rules.allowed_weekdays:
            continue
        if d in excluded:
            continue
        if iso_week_key(d) in booked_weeks:
            continue
        candidates.append(d)

    candidates.sort(key=lambda d: (iso_week_key(d), priority_map.get(d.weekday(), 99), d))
    return candidates


def is_in_hot_cancellation_window(now_hkt: datetime, rules: BookingRules, booked_weeks: Set[str]) -> bool:
    """Return True if an eligible play date is 12h to 52h away (peak cancellation window)."""
    today = now_hkt.date()
    pref_h, pref_m = [int(x) for x in rules.primary_preferred_time.split(":")]
    for d in candidate_play_dates(today, rules, booked_weeks, include_today=False):
        target_dt = datetime(d.year, d.month, d.day, pref_h, pref_m, tzinfo=HKT)
        hours_away = (target_dt - now_hkt).total_seconds() / 3600.0
        if 12.0 <= hours_away <= 52.0:
            return True
    return False


def _parse_hhmm_window(spec: str) -> Tuple[int, int]:
    start_s, end_s = spec.split("-", 1)
    return time_to_minutes(start_s.strip()), time_to_minutes(end_s.strip())


def is_in_blackout(now_hkt: datetime, schedule: ScheduleConfig) -> bool:
    now_min = now_hkt.hour * 60 + now_hkt.minute
    for spec in schedule.blackout_windows:
        try:
            start_min, end_min = _parse_hhmm_window(spec)
        except Exception:
            continue
        if start_min <= now_min < end_min:
            return True
    return False


def is_within_operating_hours(now_hkt: datetime, schedule: ScheduleConfig) -> bool:
    """Return True if HKT wall-clock is inside configured hours and not in a blackout window."""
    if is_in_blackout(now_hkt, schedule):
        return False
    now_min = now_hkt.hour * 60 + now_hkt.minute
    start_min = time_to_minutes(schedule.operating_hours_start)
    end_min = time_to_minutes(schedule.operating_hours_end)
    return start_min <= now_min < end_min
