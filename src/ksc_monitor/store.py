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
