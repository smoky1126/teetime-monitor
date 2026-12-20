from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional, Tuple

HKT = timezone(timedelta(hours=8))


class MonitorError(Exception):
    """Base error for KSC Tee Monitor."""


class SessionKickedOutError(MonitorError):
    """Raised when the user's phone has an active JCKSC session (we tap CANCEL and never take over)."""


@dataclass(frozen=True)
class TeeSlot:
    """Represents a single tee-time row on KSC's Reservation Status screen."""

    play_date: date
    course: str
    tee_time: str  # Normalized "HH:MM"
    available_spots: int
    raw_identifier: str = ""

    @property
    def parsed_time(self) -> time:
        hour, minute = self.tee_time.split(":")
        return time(int(hour), int(minute))

    @property
    def minutes_from_midnight(self) -> int:
        t = self.parsed_time
        return t.hour * 60 + t.minute


@dataclass(frozen=True)
class AlertPayload:
    """Normalized notification payload sent via ntfy, Gmail, and/or WhatsApp."""

    status: str
    play_date: Optional[date] = None
    course: Optional[str] = None
    tee_time: Optional[str] = None
    players: Optional[int] = None
    message: str = ""
    screenshot_path: Optional[str] = None
    ntfy_actions: Tuple[str, ...] = ()
    timestamp_hkt: str = field(default_factory=lambda: datetime.now(HKT).isoformat())


def iso_week_key(d: date) -> str:
    """Return canonical ISO week identifier, e.g. '2026-W51'."""
    iso_year, iso_week, _ = d.isocalendar()
    return f"{iso_year}-W{iso_week:02d}"


def normalize_time_str(raw: str) -> str:
    """Normalize time strings like '7:48', '07:48 AM', '07:48:00' to 'HH:MM'."""
    cleaned = raw.strip().upper()
    is_pm = "PM" in cleaned
    is_am = "AM" in cleaned
    cleaned = cleaned.replace("AM", "").replace("PM", "").strip()
    parts = cleaned.split(":")
    if len(parts) < 2:
        raise ValueError(f"Unrecognized time format: {raw!r}")
    hour = int(parts[0])
    minute = int(parts[1][:2])
    if is_pm and hour != 12:
        hour += 12
    elif is_am and hour == 12:
        hour = 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"Out-of-range time: {raw!r}")
    return f"{hour:02d}:{minute:02d}"


def time_to_minutes(hhmm: str) -> int:
    normalized = normalize_time_str(hhmm)
    h, m = normalized.split(":")
    return int(h) * 60 + int(m)
