from __future__ import annotations

import sqlite3
from datetime import date, datetime
from pathlib import Path
from typing import Dict, List, Optional, Set

from .models import AlertPayload, HKT, iso_week_key

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS confirmed_bookings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    week_key TEXT NOT NULL,
    play_date TEXT NOT NULL,
    course TEXT NOT NULL,
    tee_time TEXT NOT NULL,
    players INTEGER NOT NULL,
    source TEXT NOT NULL DEFAULT 'live_sync',
    created_at_hkt TEXT NOT NULL,
    UNIQUE(week_key, play_date, tee_time)
);

CREATE TABLE IF NOT EXISTS alert_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp_hkt TEXT NOT NULL,
    status TEXT NOT NULL,
    play_date TEXT,
    course TEXT,
    tee_time TEXT,
    message TEXT,
    screenshot_path TEXT
);

CREATE TABLE IF NOT EXISTS alerted_slots (
    slot_key TEXT PRIMARY KEY,
    last_alerted_ts REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS slot_states (
    slot_key TEXT PRIMARY KEY,
    is_open INTEGER NOT NULL,
    last_spots INTEGER NOT NULL DEFAULT 0,
    updated_ts REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS ignored_slots (
    slot_key TEXT PRIMARY KEY,
    reason TEXT NOT NULL DEFAULT 'user',
    created_at_hkt TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ignored_dates (
    play_date TEXT PRIMARY KEY,
    reason TEXT NOT NULL DEFAULT 'user',
    created_at_hkt TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS processed_commands (
    cmd_id TEXT PRIMARY KEY,
    command_text TEXT NOT NULL,
    processed_at_hkt TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kv_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class StateStore:
    """SQLite state store for alert cooldown deduplication and optional weekly booking sync."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def get_booked_weeks(self, max_per_week: int = 1) -> Set[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT week_key, COUNT(*) AS cnt FROM confirmed_bookings GROUP BY week_key HAVING cnt >= ?",
                (max_per_week,),
            ).fetchall()
            return {str(r["week_key"]) for r in rows}

    def record_confirmed_booking(
        self,
        play_date: date,
        course: str,
        tee_time: str,
        players: int,
        source: str = "live_sync",
        max_per_week: int = 1,
    ) -> bool:
        wk = iso_week_key(play_date)
        now_str = datetime.now(HKT).isoformat()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM confirmed_bookings WHERE week_key = ?",
                (wk,),
            ).fetchone()
            if row and int(row["cnt"]) >= max_per_week:
                conn.rollback()
                return False
            conn.execute(
                """
                INSERT OR IGNORE INTO confirmed_bookings
                (week_key, play_date, course, tee_time, players, source, created_at_hkt)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (wk, play_date.isoformat(), course, tee_time, players, source, now_str),
            )
            conn.commit()
            return True

    def clear_week(self, week_key: str) -> int:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM confirmed_bookings WHERE week_key = ?", (week_key,))
            conn.commit()
            return cur.rowcount

    def record_alert(self, payload: AlertPayload) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO alert_history
                (timestamp_hkt, status, play_date, course, tee_time, message, screenshot_path)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    payload.timestamp_hkt,
                    payload.status,
                    payload.play_date.isoformat() if payload.play_date else None,
                    payload.course,
                    payload.tee_time,
                    payload.message,
                    payload.screenshot_path,
                ),
            )
            conn.commit()

    def list_alerts(self, limit: int = 15) -> List[Dict[str, object]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM alert_history ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def should_alert_slot(self, slot_key: str, now_ts: float, cooldown_seconds: float) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT last_alerted_ts FROM alerted_slots WHERE slot_key = ?",
                (slot_key,),
            ).fetchone()
            if row is None:
                return True
            return (now_ts - float(row["last_alerted_ts"])) >= cooldown_seconds

    def mark_slot_alerted(self, slot_key: str, now_ts: float) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO alerted_slots (slot_key, last_alerted_ts)
                VALUES (?, ?)
                ON CONFLICT(slot_key) DO UPDATE SET last_alerted_ts = excluded.last_alerted_ts
                """,
                (slot_key, now_ts),
            )
            conn.commit()

    def update_slot_state(self, slot_key: str, is_open: bool, spots: int, now_ts: float) -> bool:
        """Persist current open/full state for slot_key. Returns True iff slot transitioned NOT open -> OPEN."""
        new_flag = 1 if is_open else 0
        with self._connect() as conn:
            row = conn.execute("SELECT is_open FROM slot_states WHERE slot_key = ?", (slot_key,)).fetchone()
            was_open = bool(row["is_open"]) if row is not None else False
            conn.execute(
                """
                INSERT INTO slot_states (slot_key, is_open, last_spots, updated_ts)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(slot_key) DO UPDATE SET
                    is_open = excluded.is_open,
                    last_spots = excluded.last_spots,
                    updated_ts = excluded.updated_ts
                """,
                (slot_key, new_flag, int(spots), now_ts),
            )
            conn.commit()
            return bool(is_open and not was_open)

    def ignore_slot(self, slot_key: str, reason: str = "user") -> None:
        now_str = datetime.now(HKT).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO ignored_slots (slot_key, reason, created_at_hkt)
                VALUES (?, ?, ?)
                ON CONFLICT(slot_key) DO UPDATE SET reason = excluded.reason, created_at_hkt = excluded.created_at_hkt
                """,
                (slot_key, reason, now_str),
            )
            conn.commit()

    def is_slot_ignored(self, slot_key: str) -> bool:
        with self._connect() as conn:
            return conn.execute("SELECT 1 FROM ignored_slots WHERE slot_key = ?", (slot_key,)).fetchone() is not None

    def unignore_slot(self, slot_key: str) -> int:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM ignored_slots WHERE slot_key = ?", (slot_key,))
            conn.commit()
            return cur.rowcount

    def list_ignored_slots(self, profile_id: Optional[str] = None) -> List[Dict[str, object]]:
        with self._connect() as conn:
            items = [dict(r) for r in conn.execute("SELECT * FROM ignored_slots ORDER BY created_at_hkt DESC").fetchall()]
        if profile_id is None:
            return items
        if profile_id == "owner":
            return [r for r in items if not str(r["slot_key"]).startswith("sub:")]
        prefix = f"sub:{profile_id}|"
        return [r for r in items if str(r["slot_key"]).startswith(prefix)]

    def ignore_date(self, play_date_str: str, reason: str = "user") -> None:
        now_str = datetime.now(HKT).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO ignored_dates (play_date, reason, created_at_hkt)
                VALUES (?, ?, ?)
                ON CONFLICT(play_date) DO UPDATE SET reason = excluded.reason, created_at_hkt = excluded.created_at_hkt
                """,
                (play_date_str, reason, now_str),
            )
            conn.commit()

    def is_date_ignored(self, play_date_str: str) -> bool:
        with self._connect() as conn:
            return conn.execute("SELECT 1 FROM ignored_dates WHERE play_date = ?", (play_date_str,)).fetchone() is not None

    def get_ignored_dates(self) -> Set[date]:
        out: Set[date] = set()
        with self._connect() as conn:
            for r in conn.execute("SELECT play_date FROM ignored_dates").fetchall():
                raw = str(r["play_date"])
                if raw.startswith("sub:"):
                    continue
                try:
                    out.add(date.fromisoformat(raw))
                except ValueError:
                    pass
        return out

    def unignore_date(self, play_date_str: str) -> int:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM ignored_dates WHERE play_date = ?", (play_date_str,))
            conn.commit()
            return cur.rowcount

    def list_ignored_dates(self, profile_id: Optional[str] = None) -> List[Dict[str, object]]:
        with self._connect() as conn:
            items = [dict(r) for r in conn.execute("SELECT * FROM ignored_dates ORDER BY play_date ASC").fetchall()]
        if profile_id is None:
            return items
        if profile_id == "owner":
            return [r for r in items if not str(r["play_date"]).startswith("sub:")]
        prefix = f"sub:{profile_id}|"
        return [r for r in items if str(r["play_date"]).startswith(prefix)]

    def clear_all_ignores(self, profile_id: Optional[str] = None) -> int:
        with self._connect() as conn:
            if profile_id is None:
                c1 = conn.execute("DELETE FROM ignored_slots").rowcount
                c2 = conn.execute("DELETE FROM ignored_dates").rowcount
            elif profile_id == "owner":
                c1 = conn.execute("DELETE FROM ignored_slots WHERE slot_key NOT LIKE 'sub:%'").rowcount
                c2 = conn.execute("DELETE FROM ignored_dates WHERE play_date NOT LIKE 'sub:%'").rowcount
            else:
                prefix = f"sub:{profile_id}|%"
                c1 = conn.execute("DELETE FROM ignored_slots WHERE slot_key LIKE ?", (prefix,)).rowcount
                c2 = conn.execute("DELETE FROM ignored_dates WHERE play_date LIKE ?", (prefix,)).rowcount
            conn.commit()
            return c1 + c2

    def is_cmd_processed(self, cmd_id: str) -> bool:
        with self._connect() as conn:
            return conn.execute("SELECT 1 FROM processed_commands WHERE cmd_id = ?", (cmd_id,)).fetchone() is not None

    def mark_cmd_processed(self, cmd_id: str, command_text: str) -> None:
        now_str = datetime.now(HKT).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO processed_commands (cmd_id, command_text, processed_at_hkt) VALUES (?, ?, ?)",
                (cmd_id, command_text, now_str),
            )
            conn.commit()

    def get_kv(self, key: str, default: str = "") -> str:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM kv_state WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row is not None else default

    def set_kv(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO kv_state (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
            conn.commit()

    def get_paused_until(self) -> float:
        return self.get_profile_paused_until("owner")

    def set_paused_until(self, until_ts: float) -> None:
        self.set_profile_paused_until("owner", until_ts)

    def get_profile_paused_until(self, profile_id: str) -> float:
        key = "paused_until_ts" if profile_id == "owner" else f"sub:{profile_id}|paused_until_ts"
        try:
            return float(self.get_kv(key, "0"))
        except ValueError:
            return 0.0

    def set_profile_paused_until(self, profile_id: str, until_ts: float) -> None:
        key = "paused_until_ts" if profile_id == "owner" else f"sub:{profile_id}|paused_until_ts"
        self.set_kv(key, str(float(until_ts)))

    def purge_subscriber(self, sub_id: str) -> int:
        """Completely erase all persisted state, ignores, and cooldowns for a subscriber."""
        prefix = f"sub:{sub_id}|%"
        with self._connect() as conn:
            total = 0
            total += conn.execute("DELETE FROM alerted_slots WHERE slot_key LIKE ?", (prefix,)).rowcount
            total += conn.execute("DELETE FROM slot_states WHERE slot_key LIKE ?", (prefix,)).rowcount
            total += conn.execute("DELETE FROM ignored_slots WHERE slot_key LIKE ?", (prefix,)).rowcount
            total += conn.execute("DELETE FROM ignored_dates WHERE play_date LIKE ?", (prefix,)).rowcount
            total += conn.execute("DELETE FROM kv_state WHERE key LIKE ?", (prefix,)).rowcount
            conn.commit()
            return total
