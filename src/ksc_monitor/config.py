from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

from .models import normalize_time_str


def _load_env_file(path: Path, *, override: bool = False) -> None:
    """Zero-dependency .env parser."""
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and (override or key not in os.environ):
            os.environ[key] = val


@dataclass
class BookingRules:
    course: str = "South"
    courses: List[str] = field(default_factory=list)
    players: int = 1
    earliest_time: str = "07:30"
    latest_time: str = "07:48"
    preferred_times: List[str] = field(default_factory=lambda: ["07:48", "07:39", "07:30"])
    allowed_weekdays: List[int] = field(default_factory=lambda: [0, 1, 2, 3, 4, 5, 6])
    weekday_priority: List[int] = field(default_factory=lambda: [1, 2, 3, 0, 4, 5, 6])
    max_bookings_per_week: int = 1
    ignore_existing_bookings: bool = True
    advance_days: int = 7
    exclude_dates: List[date] = field(default_factory=list)

    @property
    def target_courses(self) -> List[str]:
        raw = self.courses if self.courses else [self.course]
        seen = set()
        out: List[str] = []
        for item in raw:
            for part in str(item).split(","):
                name = part.strip()
                if name and name.lower() not in seen:
                    seen.add(name.lower())
                    out.append(name)
        return out or ["South"]

    @property
    def primary_preferred_time(self) -> str:
        return self.preferred_times[0] if self.preferred_times else self.latest_time


@dataclass
class DriverConfig:
    android_avd_name: str = "ksc_avd"
    android_port: int = 5560
    android_device_name: str = "emulator-5560"
    android_app_package: str = "hk.org.kscgolf.booking"
    on_demand_emulator: bool = True
    max_slot_scrolls: int = 8


@dataclass
class ScheduleConfig:
    timezone: str = "Asia/Hong_Kong"
    poll_interval_seconds: int = 180
    hot_window_poll_seconds: int = 120
    alert_cooldown_minutes: int = 30
    alert_once_while_open: bool = True
    post_alert_pause_minutes: int = 10
    session_kicked_pause_minutes: int = 5
    allow_session_takeover: bool = False
    operating_hours_start: str = "09:00"
    operating_hours_end: str = "20:00"
    blackout_windows: List[str] = field(default_factory=lambda: ["09:20-10:30"])
    failure_alert_threshold: int = 3
    artifact_retention_days: int = 14


@dataclass
class StorageConfig:
    db_path: str = "data/monitor.db"
    artifacts_dir: str = "data/artifacts"


@dataclass
class NotificationConfig:
    ntfy_enabled: bool = True
    ntfy_server: str = "https://ntfy.sh"
    ntfy_topic: str = ""
    ntfy_cmd_topic: str = ""
    ntfy_actions_enabled: bool = True

    @property
    def effective_ntfy_cmd_topic(self) -> str:
        if self.ntfy_cmd_topic:
            return self.ntfy_cmd_topic
        return f"{self.ntfy_topic}-cmd" if self.ntfy_topic else ""
    gmail_enabled: bool = False
    gmail_from: str = ""
    gmail_to: str = ""
    gmail_app_password: str = ""
    whatsapp_enabled: bool = False
    whatsapp_provider: str = "callmebot"
    callmebot_phone: str = ""
    callmebot_apikey: str = ""
    twilio_sid: str = ""
    twilio_token: str = ""
    twilio_from: str = ""
    twilio_to: str = ""
    meta_wa_phone_id: str = ""
    meta_wa_token: str = ""
    meta_wa_to: str = ""


@dataclass
class Credentials:
    username: str = ""
    password: str = ""


@dataclass
class SubscriberProfile:
    """Isolated alert profile for a friend sharing the same workstation scanner."""

    id: str
    name: str = ""
    enabled: bool = True
    courses: List[str] = field(default_factory=lambda: ["South"])
    players: int = 1
    earliest_time: str = "07:30"
    latest_time: str = "07:48"
    weekday_earliest_time: Optional[str] = None
    weekday_latest_time: Optional[str] = None
    weekend_earliest_time: Optional[str] = None
    weekend_latest_time: Optional[str] = None
    preferred_times: List[str] = field(default_factory=list)
    allowed_weekdays: List[int] = field(default_factory=lambda: [0, 1, 2, 3, 4, 5, 6])
    exclude_dates: List[date] = field(default_factory=list)
    ntfy_topic_env: str = ""
    ntfy_cmd_topic_env: str = ""
    ntfy_topic: str = ""
    ntfy_cmd_topic: str = ""
    ntfy_actions_enabled: bool = True

    @property
    def target_courses(self) -> List[str]:
        seen = set()
        out: List[str] = []
        for item in self.courses or ["South"]:
            for part in str(item).split(","):
                name = part.strip()
                if name and name.lower() not in seen:
                    seen.add(name.lower())
                    out.append(name)
        return out or ["South"]

    @property
    def effective_ntfy_cmd_topic(self) -> str:
        if self.ntfy_cmd_topic:
            return self.ntfy_cmd_topic
        return f"{self.ntfy_topic}-cmd" if self.ntfy_topic else ""

    def time_window_for_date(self, play_date: date) -> tuple:
        if play_date.weekday() >= 5:
            start = self.weekend_earliest_time or self.earliest_time
            end = self.weekend_latest_time or self.latest_time
        else:
            start = self.weekday_earliest_time or self.earliest_time
            end = self.weekday_latest_time or self.latest_time
        return normalize_time_str(start), normalize_time_str(end)


@dataclass
class AppConfig:
    base_dir: Path
    booking: BookingRules
    driver: DriverConfig
    schedule: ScheduleConfig
    storage: StorageConfig
    notifications: NotificationConfig
    credentials: Credentials
    subscribers: List[SubscriberProfile] = field(default_factory=list)
    config_path: Optional[Path] = None
    env_path: Optional[Path] = None

    def resolve_path(self, rel_or_abs: str) -> Path:
        p = Path(rel_or_abs)
        return p if p.is_absolute() else (self.base_dir / p)


def _parse_exclude_dates(raw_dates: Optional[List[str]]) -> List[date]:
    return [date.fromisoformat(str(item).strip()) for item in (raw_dates or [])]


def load_config(
    config_path: str = "config/config.yaml",
    env_file: Optional[str] = None,
    *,
    override_env: bool = False,
) -> AppConfig:
    cfg_path = Path(config_path).resolve()
    base_dir = cfg_path.parent.parent if cfg_path.parent.name == "config" else cfg_path.parent

    resolved_env = Path(env_file).resolve() if env_file else (base_dir / ".env")
    _load_env_file(resolved_env, override=override_env)

    with cfg_path.open("r", encoding="utf-8") as fh:
        raw: Dict[str, Any] = yaml.safe_load(fh) or {}

    b_raw = raw.get("booking", {})
    raw_courses = b_raw.get("courses")
    if isinstance(raw_courses, str):
        parsed_courses = [c.strip() for c in raw_courses.split(",") if c.strip()]
    elif isinstance(raw_courses, list):
        parsed_courses = [str(c).strip() for c in raw_courses if str(c).strip()]
    else:
        parsed_courses = []
    single_course = str(b_raw.get("course", parsed_courses[0] if parsed_courses else "South")).strip()
    if not parsed_courses:
        parsed_courses = [c.strip() for c in single_course.split(",") if c.strip()] or ["South"]

    raw_pref = b_raw.get("preferred_times", ["07:48", "07:39", "07:30"])
    booking = BookingRules(
        course=parsed_courses[0],
        courses=parsed_courses,
        players=int(b_raw.get("players", 1)),
        earliest_time=normalize_time_str(str(b_raw.get("earliest_time", "07:30"))),
        latest_time=normalize_time_str(str(b_raw.get("latest_time", "07:48"))),
        preferred_times=[normalize_time_str(str(t)) for t in raw_pref],
        allowed_weekdays=[int(x) for x in b_raw.get("allowed_weekdays", [0, 1, 2, 3, 4, 5, 6])],
        weekday_priority=[int(x) for x in b_raw.get("weekday_priority", [1, 2, 3, 0, 4, 5, 6])],
        max_bookings_per_week=int(b_raw.get("max_bookings_per_week", 1)),
        ignore_existing_bookings=bool(b_raw.get("ignore_existing_bookings", True)),
        advance_days=int(b_raw.get("advance_days", 7)),
        exclude_dates=_parse_exclude_dates(b_raw.get("exclude_dates")),
    )

    d_raw = raw.get("driver", {})
    port = int(d_raw.get("android_port", 5560))
    driver = DriverConfig(
        android_avd_name=str(d_raw.get("android_avd_name", "ksc_avd")).strip(),
        android_port=port,
        android_device_name=str(d_raw.get("android_device_name", f"emulator-{port}")).strip(),
        android_app_package=str(d_raw.get("android_app_package", "hk.org.kscgolf.booking")).strip(),
        on_demand_emulator=bool(d_raw.get("on_demand_emulator", True)),
        max_slot_scrolls=int(d_raw.get("max_slot_scrolls", 8)),
    )

    s_raw = raw.get("schedule", {})
    schedule = ScheduleConfig(
        timezone=str(s_raw.get("timezone", "Asia/Hong_Kong")),
        poll_interval_seconds=int(s_raw.get("poll_interval_seconds", 180)),
        hot_window_poll_seconds=int(s_raw.get("hot_window_poll_seconds", 120)),
        alert_cooldown_minutes=int(s_raw.get("alert_cooldown_minutes", 30)),
        alert_once_while_open=bool(s_raw.get("alert_once_while_open", True)),
        post_alert_pause_minutes=int(s_raw.get("post_alert_pause_minutes", 10)),
        session_kicked_pause_minutes=int(s_raw.get("session_kicked_pause_minutes", 5)),
        allow_session_takeover=bool(s_raw.get("allow_session_takeover", False)),
        operating_hours_start=str(s_raw.get("operating_hours_start", "09:00")),
        operating_hours_end=str(s_raw.get("operating_hours_end", "20:00")),
        blackout_windows=[str(x).strip() for x in (s_raw.get("blackout_windows") or [])],
        failure_alert_threshold=int(s_raw.get("failure_alert_threshold", 3)),
        artifact_retention_days=int(s_raw.get("artifact_retention_days", 14)),
    )

    st_raw = raw.get("storage", {})
    storage = StorageConfig(
        db_path=str(st_raw.get("db_path", "data/monitor.db")),
        artifacts_dir=str(st_raw.get("artifacts_dir", "data/artifacts")),
    )

    n_raw = raw.get("notifications", {})
    notifications = NotificationConfig(
        ntfy_enabled=bool(n_raw.get("ntfy_enabled", True)),
        ntfy_server=os.getenv("NTFY_SERVER", "https://ntfy.sh").strip().rstrip("/"),
        ntfy_topic=os.getenv("NTFY_TOPIC", "").strip(),
        ntfy_cmd_topic=os.getenv("NTFY_CMD_TOPIC", "").strip(),
        ntfy_actions_enabled=bool(n_raw.get("ntfy_actions_enabled", True)),
        gmail_enabled=bool(n_raw.get("gmail_enabled", False)),
        gmail_from=os.getenv("GMAIL_FROM", "").strip(),
        gmail_to=os.getenv("GMAIL_TO", "").strip(),
        gmail_app_password=os.getenv("GMAIL_APP_PASSWORD", "").strip(),
        whatsapp_enabled=bool(n_raw.get("whatsapp_enabled", False)),
        whatsapp_provider=str(n_raw.get("whatsapp_provider", "callmebot")).strip().lower(),
        callmebot_phone=os.getenv("WHATSAPP_CALLMEBOT_PHONE", "").strip(),
        callmebot_apikey=os.getenv("WHATSAPP_CALLMEBOT_APIKEY", "").strip(),
        twilio_sid=os.getenv("TWILIO_ACCOUNT_SID", "").strip(),
        twilio_token=os.getenv("TWILIO_AUTH_TOKEN", "").strip(),
        twilio_from=os.getenv("TWILIO_WHATSAPP_FROM", "").strip(),
        twilio_to=os.getenv("TWILIO_WHATSAPP_TO", "").strip(),
        meta_wa_phone_id=os.getenv("META_WA_PHONE_NUMBER_ID", "").strip(),
        meta_wa_token=os.getenv("META_WA_ACCESS_TOKEN", "").strip(),
        meta_wa_to=os.getenv("META_WA_TO", "").strip(),
    )

    credentials = Credentials(
        username=os.getenv("KSC_USERNAME", "").strip(),
        password=os.getenv("KSC_PASSWORD", "").strip(),
    )

    subscribers: List[SubscriberProfile] = []
    for item in (raw.get("subscribers") or []):
        if not isinstance(item, dict):
            continue
        sub_id = str(item.get("id") or "").strip().lower()
        if not sub_id:
            continue
        raw_sub_courses = item.get("courses")
        if isinstance(raw_sub_courses, str):
            sub_courses = [c.strip() for c in raw_sub_courses.split(",") if c.strip()]
        elif isinstance(raw_sub_courses, list):
            sub_courses = [str(c).strip() for c in raw_sub_courses if str(c).strip()]
        else:
            sub_courses = [str(item.get("course", "South")).strip()]
        topic_env = str(item.get("ntfy_topic_env", "")).strip()
        cmd_env = str(item.get("ntfy_cmd_topic_env", "")).strip()
        resolved_topic = (
            os.getenv(topic_env, "").strip() if topic_env else str(item.get("ntfy_topic", "")).strip()
        )
        resolved_cmd_topic = (
            os.getenv(cmd_env, "").strip() if cmd_env else str(item.get("ntfy_cmd_topic", "")).strip()
        )
        wday_start = item.get("weekday_earliest_time")
        wday_end = item.get("weekday_latest_time")
        wknd_start = item.get("weekend_earliest_time")
        wknd_end = item.get("weekend_latest_time")
        subscribers.append(
            SubscriberProfile(
                id=sub_id,
                name=str(item.get("name") or sub_id).strip(),
                enabled=bool(item.get("enabled", True)),
                courses=sub_courses or ["South"],
                players=int(item.get("players", 1)),
                earliest_time=normalize_time_str(str(item.get("earliest_time", wday_start or "06:00"))),
                latest_time=normalize_time_str(str(item.get("latest_time", wday_end or "08:00"))),
                weekday_earliest_time=normalize_time_str(str(wday_start)) if wday_start else None,
                weekday_latest_time=normalize_time_str(str(wday_end)) if wday_end else None,
                weekend_earliest_time=normalize_time_str(str(wknd_start)) if wknd_start else None,
                weekend_latest_time=normalize_time_str(str(wknd_end)) if wknd_end else None,
                preferred_times=[normalize_time_str(str(t)) for t in (item.get("preferred_times") or [])],
                allowed_weekdays=[int(x) for x in item.get("allowed_weekdays", [0, 1, 2, 3, 4, 5, 6])],
                exclude_dates=_parse_exclude_dates(item.get("exclude_dates")),
                ntfy_topic_env=topic_env,
                ntfy_cmd_topic_env=cmd_env,
                ntfy_topic=resolved_topic,
                ntfy_cmd_topic=resolved_cmd_topic,
                ntfy_actions_enabled=bool(item.get("ntfy_actions_enabled", True)),
            )
        )

    return AppConfig(
        base_dir=base_dir,
        booking=booking,
        driver=driver,
        schedule=schedule,
        storage=storage,
        notifications=notifications,
        credentials=credentials,
        subscribers=subscribers,
        config_path=cfg_path,
        env_path=resolved_env,
    )
