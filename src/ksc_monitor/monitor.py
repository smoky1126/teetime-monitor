from __future__ import annotations

import logging
import os
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

from .config import AppConfig, SubscriberProfile, load_config
from .models import AlertPayload, HKT, SessionKickedOutError, TeeSlot, iso_week_key, normalize_time_str, time_to_minutes
from .notifier import Notifier
from .planner import (
    candidate_play_dates,
    is_in_hot_cancellation_window,
    is_within_operating_hours,
)
from .store import StateStore

logger = logging.getLogger(__name__)

_BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")
_TIME_RE = re.compile(r"^\d{2}:\d{2}$")
_DATE_RE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")


@dataclass(frozen=True)
class DateScanReport:
    play_date: date
    course: str
    last_update: str
    all_slots: List[TeeSlot]
    matching_slots: List[TeeSlot]
    screenshot_path: Optional[str] = None


def parse_bounds_center(bounds: str) -> Optional[Tuple[int, int]]:
    m = _BOUNDS_RE.match(bounds.strip())
    if not m:
        return None
    x1, y1, x2, y2 = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
    return (x1 + x2) // 2, (y1 + y2) // 2


def find_node_center(
    xml_text: str,
    *,
    text: Optional[str] = None,
    text_contains: Optional[str] = None,
    desc: Optional[str] = None,
    resource_id: Optional[str] = None,
) -> Optional[Tuple[int, int]]:
    """Locate the first matching Android UI node and return its (x, y) center."""
    root = ET.fromstring(xml_text)
    for node in root.iter("node"):
        ntext = node.attrib.get("text", "")
        ndesc = node.attrib.get("content-desc", "")
        nres = node.attrib.get("resource-id", "")
        if text is not None and ntext != text:
            continue
        if text_contains is not None and text_contains not in ntext:
            continue
        if desc is not None and ndesc != desc:
            continue
        if resource_id is not None and nres != resource_id:
            continue
        center = parse_bounds_center(node.attrib.get("bounds", ""))
        if center is not None:
            return center
    return None


def parse_dropdown_options(xml_text: str) -> Dict[str, Tuple[int, int]]:
    """Parse Android spinner/dialog options (android:id/text1) into {label: (x, y)}."""
    root = ET.fromstring(xml_text)
    options: Dict[str, Tuple[int, int]] = {}
    for node in root.iter("node"):
        if node.attrib.get("resource-id") == "android:id/text1":
            label = node.attrib.get("text", "").strip()
            center = parse_bounds_center(node.attrib.get("bounds", ""))
            if label and center:
                options[label] = center
    return options


def find_login_form_controls(
    xml_text: str,
) -> Optional[Tuple[Tuple[int, int], Tuple[int, int], Tuple[int, int]]]:
    """Detect a login form (at least 2 EditText fields + Login/Sign In button)."""
    if "Golf Booking" in xml_text and 'content-desc="accountTab"' in xml_text:
        return None
    root = ET.fromstring(xml_text)
    edits: List[Tuple[int, int]] = []
    submit: Optional[Tuple[int, int]] = None
    for node in root.iter("node"):
        cls = node.attrib.get("class", "")
        txt = (node.attrib.get("text") or "").strip().lower()
        center = parse_bounds_center(node.attrib.get("bounds", ""))
        if center is None:
            continue
        if cls == "android.widget.EditText":
            edits.append(center)
        elif txt in {"login", "log in", "sign in"} and submit is None:
            submit = center
    if len(edits) >= 2 and submit is not None:
        return edits[0], edits[1], submit
    return None


def get_edittext_texts(xml_text: str) -> List[str]:
    root = ET.fromstring(xml_text)
    return [
        (node.attrib.get("text") or "")
        for node in root.iter("node")
        if node.attrib.get("class") == "android.widget.EditText"
    ]


def find_google_save_password_dismiss(xml_text: str) -> Optional[Tuple[int, int]]:
    """Detect Android's 'Save password to Google Password Manager?' sheet and return 'Never'/'Not now'."""
    lower = xml_text.lower()
    if "google password manager" not in lower and "save password" not in lower:
        return None
    root = ET.fromstring(xml_text)
    for node in root.iter("node"):
        txt = (node.attrib.get("text") or "").strip().lower()
        if txt in {"never", "not now", "no thanks", "dismiss"}:
            center = parse_bounds_center(node.attrib.get("bounds", ""))
            if center is not None:
                return center
    return None


def find_takeover_dialog_buttons(
    xml_text: str,
) -> Optional[Tuple[Optional[Tuple[int, int]], Optional[Tuple[int, int]]]]:
    """Detect KSC's 2-button takeover prompt:
    'You have logged in with another device... Do you want to log in? [CANCEL] [OK]'.

    Requires a CANCEL button so it does NOT match the passive 1-button 'You are logged out... [OK]' notice.
    """
    lower = xml_text.lower()
    is_takeover_text = (
        "do you want to log in" in lower
        or "lose the queue position" in lower
        or "session of the other device" in lower
    )
    if not is_takeover_text and "another device" not in lower:
        return None
    root = ET.fromstring(xml_text)
    cancel_xy: Optional[Tuple[int, int]] = None
    ok_xy: Optional[Tuple[int, int]] = None
    for node in root.iter("node"):
        txt = (node.attrib.get("text") or "").strip().lower()
        center = parse_bounds_center(node.attrib.get("bounds", ""))
        if center is None:
            continue
        if txt == "cancel" and cancel_xy is None:
            cancel_xy = center
        elif txt in {"ok", "confirm", "yes"} and ok_xy is None:
            ok_xy = center
    if cancel_xy is not None:
        return (cancel_xy, ok_xy)
    return None


def find_session_popup_ok(xml_text: str) -> Optional[Tuple[int, int]]:
    """Detect non-takeover info popups (e.g. passive logged-out notice) and return OK button."""
    if find_takeover_dialog_buttons(xml_text) is not None:
        return None
    lower = xml_text.lower()
    markers = (
        "session expired",
        "logged out",
        "login again",
        "sign in again",
        "unable to log in",
        "please enter both",
    )
    if not any(m in lower for m in markers):
        return None
    root = ET.fromstring(xml_text)
    for node in root.iter("node"):
        txt = (node.attrib.get("text") or "").strip().lower()
        if txt in {"ok", "confirm", "yes", "close"}:
            center = parse_bounds_center(node.attrib.get("bounds", ""))
            if center is not None:
                return center
    return None


def escape_adb_input_text(value: str) -> str:
    """Escape text safely for `adb shell input text`."""
    out: List[str] = []
    for ch in value:
        if ch == " ":
            out.append("%s")
        elif ch in "\\\"'`$&|;<>()[]{}*?~!#":
            out.append("\\" + ch)
        else:
            out.append(ch)
    return "".join(out)


def parse_reservation_status_xml(
    xml_text: str,
    play_date: date,
    course: str,
) -> Tuple[str, List[TeeSlot]]:
    """Parse JCKSC's native 'Reservation Status' XML screen into (last_update_text, slots)."""
    root = ET.fromstring(xml_text)
    last_update = ""
    for node in root.iter("node"):
        txt = node.attrib.get("text", "")
        if txt.startswith("Last update:"):
            last_update = txt
            break

    slots: List[TeeSlot] = []
    for sv in root.iter("node"):
        if sv.attrib.get("class") != "android.widget.ScrollView":
            continue
        children = list(sv)
        if not children:
            continue
        grid = children[0]
        items = list(grid)
        idx = 0
        while idx < len(items):
            txt = items[idx].attrib.get("text", "").strip()
            if _TIME_RE.match(txt) and idx + 4 < len(items):
                cells = items[idx + 1 : idx + 5]
                open_count = 0
                for cell in cells:
                    cell_texts = [
                        n.attrib.get("text", "").strip().upper()
                        for n in cell.iter("node")
                        if n.attrib.get("text", "").strip()
                    ]
                    if "X" not in cell_texts:
                        open_count += 1
                slots.append(
                    TeeSlot(
                        play_date=play_date,
                        course=course,
                        tee_time=normalize_time_str(txt),
                        available_spots=open_count,
                        raw_identifier=txt,
                    )
                )
                idx += 5
            else:
                idx += 1
        if slots:
            break

    return last_update, slots


def filter_matching_slots(slots: Sequence[TeeSlot], cfg: AppConfig) -> List[TeeSlot]:
    """Return open slots matching course(s), minimum spots, weekdays, exclusions, and time window."""
    rules = cfg.booking
    allowed_courses = {c.strip().lower() for c in rules.target_courses}
    earliest = time_to_minutes(rules.earliest_time)
    latest = time_to_minutes(rules.latest_time)
    primary = time_to_minutes(rules.primary_preferred_time)
    pref_rank = {normalize_time_str(t): idx for idx, t in enumerate(rules.preferred_times)}
    excluded = set(rules.exclude_dates)

    matched: List[TeeSlot] = []
    for s in slots:
        if s.course.strip().lower() not in allowed_courses:
            continue
        if s.available_spots < rules.players:
            continue
        if s.play_date.weekday() not in rules.allowed_weekdays:
            continue
        if s.play_date in excluded:
            continue
        if not (earliest <= s.minutes_from_midnight <= latest):
            continue
        matched.append(s)

    matched.sort(
        key=lambda s: (
            pref_rank.get(s.tee_time, 999),
            abs(s.minutes_from_midnight - primary),
            -s.minutes_from_midnight,
        )
    )
    return matched


def filter_matching_slots_for_subscriber(
    slots: Sequence[TeeSlot],
    sub: SubscriberProfile,
) -> List[TeeSlot]:
    """Return open slots matching an isolated friend subscriber's rules (supporting weekday vs weekend windows)."""
    if not sub.enabled:
        return []
    allowed_courses = {c.strip().lower() for c in sub.target_courses}
    excluded = set(sub.exclude_dates)
    pref_rank = {normalize_time_str(t): idx for idx, t in enumerate(sub.preferred_times)}

    matched: List[TeeSlot] = []
    for s in slots:
        if s.course.strip().lower() not in allowed_courses:
            continue
        if s.available_spots < sub.players:
            continue
        if s.play_date.weekday() not in sub.allowed_weekdays:
            continue
        if s.play_date in excluded:
            continue
        start_t, end_t = sub.time_window_for_date(s.play_date)
        if not (time_to_minutes(start_t) <= s.minutes_from_midnight <= time_to_minutes(end_t)):
            continue
        matched.append(s)

    matched.sort(
        key=lambda s: (
            pref_rank.get(s.tee_time, 999),
            s.minutes_from_midnight,
        )
    )
    return matched


def find_scrollview_swipe_coords(xml_text: str) -> Tuple[int, int, int, int]:
    """Return safe (x1, y1, x2, y2) swipe-up coordinates inside the Reservation Status ScrollView."""
    try:
        root = ET.fromstring(xml_text)
        for node in root.iter("node"):
            if node.attrib.get("class") == "android.widget.ScrollView":
                m = _BOUNDS_RE.match(node.attrib.get("bounds", "").strip())
                if m:
                    x1, y1, x2, y2 = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
                    cx = (x1 + x2) // 2
                    start_y = y1 + int((y2 - y1) * 0.80)
                    end_y = y1 + int((y2 - y1) * 0.22)
                    if start_y > end_y + 100:
                        return cx, start_y, cx, end_y
    except ET.ParseError:
        pass
    return 540, 1750, 540, 800


class EmulatorManager:
    """Manages on-demand start/stop of the dedicated Linux KVM Android emulator."""

    def __init__(self, project_dir: Path, avd_name: str = "ksc_avd", port: int = 5560) -> None:
        self.project_dir = Path(project_dir)
        self.avd_name = avd_name
        self.port = port

    def start(self) -> None:
        script = self.project_dir / "scripts" / "start_emulator.sh"
        env = dict(os.environ)
        env["AVD_NAME"] = self.avd_name
        env["EMU_PORT"] = str(self.port)
        logger.info("Booting on-demand emulator %s on port %d...", self.avd_name, self.port)
        subprocess.run(["bash", str(script)], env=env, check=True, timeout=180)

    def stop(self) -> None:
        script = self.project_dir / "scripts" / "stop_emulator.sh"
        env = dict(os.environ)
        env["EMU_PORT"] = str(self.port)
        logger.info("Stopping on-demand emulator on port %d...", self.port)
        subprocess.run(["bash", str(script)], env=env, check=False, timeout=45)


class AdbClient:
    """Thin ADB wrapper targeting a single Android emulator or USB phone serial."""

    def __init__(self, serial: str) -> None:
        self.serial = serial
        sdk_adb = os.path.join(
            os.environ.get("ANDROID_HOME", os.path.expanduser("~/Android/Sdk")),
            "platform-tools",
            "adb",
        )
        self.adb = sdk_adb if os.path.exists(sdk_adb) else "adb"

    def run(self, *args: str, check: bool = True, timeout: int = 45) -> subprocess.CompletedProcess:
        cmd = [self.adb, "-s", self.serial, *args]
        return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=check, timeout=timeout)

    def tap(self, x: int, y: int, wait_s: float = 1.5) -> None:
        self.run("shell", "input", "tap", str(x), str(y))
        if wait_s > 0:
            time.sleep(wait_s)

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 350, wait_s: float = 1.0) -> None:
        self.run("shell", "input", "swipe", str(x1), str(y1), str(x2), str(y2), str(duration_ms))
        if wait_s > 0:
            time.sleep(wait_s)

    def dump_xml(self) -> str:
        self.run("shell", "uiautomator", "dump", "/sdcard/ksc_mon.xml")
        res = self.run("exec-out", "cat", "/sdcard/ksc_mon.xml")
        return res.stdout.decode("utf-8", errors="replace")

    def screenshot(self, dest: Path) -> str:
        dest.parent.mkdir(parents=True, exist_ok=True)
        res = self.run("exec-out", "screencap", "-p")
        dest.write_bytes(res.stdout)
        return str(dest)

    def wake_and_unlock(self) -> None:
        self.run("shell", "input", "keyevent", "224", check=False)
        self.run("shell", "wm", "dismiss-keyguard", check=False)

    def launch_app(self, package: str) -> None:
        self.wake_and_unlock()
        self.run("shell", "monkey", "-p", package, "-c", "android.intent.category.LAUNCHER", "1", check=False)
        time.sleep(3.0)

    def clear_and_type(self, x: int, y: int, text: str, existing_len: int = 0) -> None:
        self.tap(x, y, wait_s=0.6)
        if existing_len > 0:
            self.run("shell", "input", "keyevent", "123", check=False)
            remaining = min(existing_len + 8, 120)
            while remaining > 0:
                chunk = min(remaining, 15)
                self.run("shell", "input", "keyevent", *(["67"] * chunk), check=False)
                remaining -= chunk
                time.sleep(0.2)
        self.run("shell", "input", "text", escape_adb_input_text(text))
        time.sleep(0.4)


class ReservationStatusMonitor:
    """Monitors JCKSC's read-only 'Reservation Status' screen and dispatches instant alerts."""

    def __init__(
        self,
        cfg: AppConfig,
        store: StateStore,
        notifier: Notifier,
        manage_emulator: Optional[bool] = None,
    ) -> None:
        self.cfg = cfg
        self.store = store
        self.notifier = notifier
        self.adb = AdbClient(cfg.driver.android_device_name)
        self.artifacts_dir = cfg.resolve_path(cfg.storage.artifacts_dir)
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        use_on_demand = cfg.driver.on_demand_emulator if manage_emulator is None else manage_emulator
        self._emu_mgr: Optional[EmulatorManager] = (
            EmulatorManager(cfg.base_dir, cfg.driver.android_avd_name, cfg.driver.android_port)
            if use_on_demand
            else None
        )
        self._alerted_in_last_scan: bool = False
        self._config_mtime: float = self._read_config_mtime()
        self._last_prune_ts: float = 0.0

    def _read_config_mtime(self) -> float:
        mtimes = [0.0]
        for p in (self.cfg.config_path, self.cfg.env_path):
            if p is not None and p.exists():
                try:
                    mtimes.append(p.stat().st_mtime)
                except OSError:
                    pass
        return max(mtimes)

    def _maybe_reload_config(self) -> bool:
        """Hot-reload config.yaml / .env if edited on disk (no service restart required)."""
        if self.cfg.config_path is None or not self.cfg.config_path.exists():
            return False
        latest_mtime = self._read_config_mtime()
        if latest_mtime <= self._config_mtime:
            return False
        try:
            new_cfg = load_config(
                str(self.cfg.config_path),
                env_file=str(self.cfg.env_path) if self.cfg.env_path else None,
                override_env=True,
            )
            self.cfg = new_cfg
            self.notifier.cfg = new_cfg.notifications
            self.adb = AdbClient(new_cfg.driver.android_device_name)
            self.artifacts_dir = new_cfg.resolve_path(new_cfg.storage.artifacts_dir)
            self.artifacts_dir.mkdir(parents=True, exist_ok=True)
            if self._emu_mgr is not None:
                self._emu_mgr = EmulatorManager(
                    new_cfg.base_dir, new_cfg.driver.android_avd_name, new_cfg.driver.android_port
                )
            self._config_mtime = latest_mtime
            logger.info(
                "Auto-reloaded config.yaml | Courses=%s | Window=%s-%s | Exclude=%s",
                ", ".join(new_cfg.booking.target_courses),
                new_cfg.booking.earliest_time,
                new_cfg.booking.latest_time,
                [d.isoformat() for d in new_cfg.booking.exclude_dates],
            )
            return True
        except Exception as exc:
            logger.warning("Skipped auto-reload of %s due to error (keeping previous valid config): %s", self.cfg.config_path, exc)
            self._config_mtime = latest_mtime
            return False

    def _prune_old_artifacts(self) -> int:
        """Remove old screenshot/debug artifacts beyond artifact_retention_days."""
        retention_days = self.cfg.schedule.artifact_retention_days
        if retention_days <= 0:
            return 0
        now_ts = time.time()
        if now_ts - self._last_prune_ts < 21600:  # check at most every 6 hours
            return 0
        self._last_prune_ts = now_ts
        cutoff = now_ts - (retention_days * 86400)
        removed = 0
        for pattern in ("open_*.png", "debug_*.png", "debug_*.xml"):
            for p in self.artifacts_dir.glob(pattern):
                try:
                    if p.stat().st_mtime < cutoff:
                        p.unlink()
                        removed += 1
                except OSError:
                    pass
        if removed:
            logger.info("Pruned %d artifact file(s) older than %d days.", removed, retention_days)
        return removed

    def _active_subscribers(self) -> List[SubscriberProfile]:
        return [s for s in self.cfg.subscribers if s.enabled and s.ntfy_topic]

    def _poll_profile_commands(
        self,
        *,
        profile_id: str,
        cmd_topic_override: Optional[str] = None,
        actions_enabled_override: Optional[bool] = None,
    ) -> List[str]:
        since_key = "ntfy_cmd_since_ts" if profile_id == "owner" else f"sub:{profile_id}|ntfy_cmd_since_ts"
        now_sec = int(time.time())
        saved_since = self.store.get_kv(since_key, "")
        if not saved_since:
            since_ts = max(1, now_sec - 600)
            self.store.set_kv(since_key, str(since_ts))
        else:
            try:
                since_ts = max(1, int(saved_since) - 5)
            except ValueError:
                since_ts = max(1, now_sec - 600)

        try:
            cmds = self.notifier.poll_ntfy_commands(
                since_ts=since_ts,
                cmd_topic_override=cmd_topic_override,
                actions_enabled_override=actions_enabled_override,
            )
        except Exception as exc:
            logger.debug("ntfy command poll skipped for %s (%s)", profile_id, exc)
            return []

        applied: List[str] = []
        max_seen_ts = since_ts
        for cmd_id, msg_time, raw_msg in cmds:
            if msg_time > max_seen_ts:
                max_seen_ts = msg_time
            scoped_cmd_id = cmd_id if profile_id == "owner" else f"sub:{profile_id}|{cmd_id}"
            if self.store.is_cmd_processed(scoped_cmd_id):
                continue
            desc = self._apply_remote_command(raw_msg, profile_id=profile_id)
            self.store.mark_cmd_processed(scoped_cmd_id, raw_msg)
            if desc:
                logger.info("Applied phone action button [%s]: %s", profile_id, desc)
                applied.append(f"[{profile_id}] {desc}")

        if max_seen_ts > since_ts:
            self.store.set_kv(since_key, str(max_seen_ts))
        return applied

    def process_remote_commands(self) -> List[str]:
        """Poll owner AND every active subscriber's isolated ntfy command topic."""
        applied: List[str] = []
        if self.cfg.notifications.ntfy_enabled and self.cfg.notifications.ntfy_actions_enabled:
            applied.extend(self._poll_profile_commands(profile_id="owner"))
        for sub in self._active_subscribers():
            if sub.ntfy_actions_enabled and sub.effective_ntfy_cmd_topic:
                applied.extend(
                    self._poll_profile_commands(
                        profile_id=sub.id,
                        cmd_topic_override=sub.effective_ntfy_cmd_topic,
                        actions_enabled_override=sub.ntfy_actions_enabled,
                    )
                )
        return applied

    def _apply_remote_command(self, raw_msg: str, *, profile_id: str = "owner") -> Optional[str]:
        parts = [p.strip() for p in raw_msg.strip().split("|")]
        if not parts or not parts[0]:
            return None
        action = parts[0].lower()

        def scope(raw_key: str) -> str:
            return raw_key if profile_id == "owner" else f"sub:{profile_id}|{raw_key}"

        if action == "ignore_slot" and len(parts) >= 4:
            key = scope(f"{parts[1]}|{parts[2]}|{normalize_time_str(parts[3])}")
            self.store.ignore_slot(key, reason="ntfy_button")
            return f"Ignored slot {key}"

        if action == "ignore_slots" and len(parts) >= 4:
            d_str, course = parts[1], parts[2]
            times = [normalize_time_str(t) for t in parts[3].split("+") if t.strip()]
            keys = []
            for t in times:
                k = scope(f"{d_str}|{course}|{t}")
                self.store.ignore_slot(k, reason="ntfy_button")
                keys.append(k)
            return f"Ignored slot(s): {', '.join(keys)}"

        if action == "skip_date" and len(parts) >= 2:
            d_obj = date.fromisoformat(parts[1])
            self.store.ignore_date(scope(d_obj.isoformat()), reason="ntfy_button")
            return f"Skipped entire date {d_obj.isoformat()}"

        if action == "pause" and len(parts) >= 2:
            try:
                mins = max(1, min(240, int(parts[1])))
            except ValueError:
                mins = 30
            self.store.set_profile_paused_until(profile_id, time.time() + mins * 60)
            return f"Paused alerts for {mins} min (profile={profile_id})"

        if action == "unignore_all":
            removed = self.store.clear_all_ignores(profile_id=profile_id)
            return f"Cleared {removed} ignored slot/date rule(s)"

        if action == "test_ack":
            label = parts[1] if len(parts) >= 2 else "ok"
            return f"Verified test button tap ({label}) — no real slots muted"

        logger.warning("Ignoring unknown ntfy command [%s]: %r", profile_id, raw_msg)
        return None

    def _sleep_with_command_polling(self, total_seconds: float, chunk_seconds: float = 30.0) -> None:
        """Sleep for total_seconds while polling remote phone button taps every ~30s."""
        end_ts = time.time() + max(0.0, total_seconds)
        while True:
            remaining = end_ts - time.time()
            if remaining <= 0:
                break
            time.sleep(min(chunk_seconds, remaining))
            self.process_remote_commands()

    def _record_window_slot_states(
        self,
        play_date: date,
        course: str,
        all_slots: Sequence[TeeSlot],
        now_ts: float,
    ) -> Set[str]:
        """Update open/full state for every slot in the target time window.

        Returns the set of slot_keys that transitioned from full/unseen -> open on this scan.
        """
        rules = self.cfg.booking
        earliest = time_to_minutes(rules.earliest_time)
        latest = time_to_minutes(rules.latest_time)
        newly_opened: Set[str] = set()
        for s in all_slots:
            if not (earliest <= s.minutes_from_midnight <= latest):
                continue
            key = f"{play_date.isoformat()}|{course}|{s.tee_time}"
            is_open_now = s.available_spots >= rules.players
            if self.store.update_slot_state(key, is_open_now, s.available_spots, now_ts):
                newly_opened.add(key)
        return newly_opened

    def _ensure_logged_in(
        self,
        xml: str,
        allow_relogin: bool = True,
        allow_takeover: bool = False,
    ) -> str:
        """Wait past splash screen; NEVER kick an active phone session unless allow_takeover=True."""
        for _ in range(10):
            if (
                "Golf Booking" in xml
                or "Reservation Status" in xml
                or find_google_save_password_dismiss(xml) is not None
                or find_takeover_dialog_buttons(xml) is not None
                or find_session_popup_ok(xml) is not None
                or find_login_form_controls(xml) is not None
            ):
                break
            time.sleep(2.0)
            xml = self.adb.dump_xml()

        gpm_xy = find_google_save_password_dismiss(xml)
        if gpm_xy is not None:
            logger.info("Dismissing Google Password Manager prompt...")
            self.adb.tap(*gpm_xy, wait_s=1.5)
            xml = self.adb.dump_xml()

        # Dismiss any stale 2-button takeover dialog before testing fresh login status
        takeover_btns = find_takeover_dialog_buttons(xml)
        if takeover_btns is not None:
            cancel_xy, _ = takeover_btns
            if cancel_xy is not None:
                logger.info("Dismissing stale takeover dialog (tapping CANCEL) before fresh check...")
                self.adb.tap(*cancel_xy, wait_s=1.5)
                xml = self.adb.dump_xml()

        ok_xy = find_session_popup_ok(xml)
        controls = find_login_form_controls(xml)
        if (ok_xy is not None or controls is not None) and not allow_relogin:
            raise SessionKickedOutError("JCKSC session logged out; pausing to avoid disturbing your phone.")

        if ok_xy is not None:
            logger.info("Dismissing session info popup...")
            self.adb.tap(*ok_xy, wait_s=2.0)
            xml = self.adb.dump_xml()
            controls = find_login_form_controls(xml)

        if controls is not None:
            user = self.cfg.credentials.username
            pwd = self.cfg.credentials.password
            if not user or not pwd:
                raise RuntimeError("JCKSC logged out, and KSC_USERNAME/KSC_PASSWORD are not set in .env.")
            user_xy, pass_xy, submit_xy = controls
            edit_texts = get_edittext_texts(xml)
            user_existing_txt = edit_texts[0] if len(edit_texts) >= 1 else ""
            logger.info("Attempting non-intrusive login from .env (allow_takeover=%s)...", allow_takeover)
            if user_existing_txt != user:
                self.adb.clear_and_type(*user_xy, user, existing_len=len(user_existing_txt))
            mid_xml = self.adb.dump_xml()
            mid_controls = find_login_form_controls(mid_xml)
            mid_texts = get_edittext_texts(mid_xml)
            if mid_controls is not None:
                pass_xy = mid_controls[1]
            pass_existing = len(mid_texts[1]) if len(mid_texts) >= 2 else 0
            self.adb.clear_and_type(*pass_xy, pwd, existing_len=pass_existing)
            self.adb.run("shell", "input", "keyevent", "111", check=False)
            time.sleep(0.6)
            post_type_xml = self.adb.dump_xml()
            refreshed = find_login_form_controls(post_type_xml)
            if refreshed is not None:
                submit_xy = refreshed[2]
            self.adb.tap(*submit_xy, wait_s=4.0)
            for _ in range(8):
                xml = self.adb.dump_xml()
                takeover_btns = find_takeover_dialog_buttons(xml)
                if takeover_btns is not None:
                    cancel_xy, ok_xy = takeover_btns
                    if not allow_takeover:
                        logger.info("Phone is currently logged in -> tapping CANCEL (never kicking your phone).")
                        if cancel_xy is not None:
                            self.adb.tap(*cancel_xy, wait_s=1.0)
                        raise SessionKickedOutError(
                            "Your phone is currently logged into JCKSC. Tapped CANCEL so your session/queue is untouched."
                        )
                    logger.info("Explicit takeover requested -> tapping OK...")
                    if ok_xy is not None:
                        self.adb.tap(*ok_xy, wait_s=3.0)
                    continue
                gpm_xy = find_google_save_password_dismiss(xml)
                if gpm_xy is not None:
                    logger.info("Dismissing Google Password Manager prompt after login...")
                    self.adb.tap(*gpm_xy, wait_s=1.5)
                    continue
                if "Golf Booking" in xml or 'content-desc="homeTab"' in xml:
                    logger.info("Login succeeded cleanly.")
                    return xml
                time.sleep(1.5)
            shot = self.adb.screenshot(self.artifacts_dir / "debug_relogin_failed.png")
            (self.artifacts_dir / "debug_relogin_failed.xml").write_text(xml, encoding="utf-8")
            raise RuntimeError(f"Login did not reach JCKSC Home screen. (debug: {shot})")
        return xml

    def _navigate_to_golf_booking(self, allow_relogin: bool = True, allow_takeover: bool = False) -> str:
        self.adb.wake_and_unlock()
        xml = self.adb.dump_xml()
        if 'resource-id="android:id/text1"' in xml:
            self.adb.run("shell", "input", "keyevent", "4")
            time.sleep(1.0)
            xml = self.adb.dump_xml()

        if self.cfg.driver.android_app_package not in xml:
            self.adb.launch_app(self.cfg.driver.android_app_package)
            xml = self.adb.dump_xml()

        xml = self._ensure_logged_in(xml, allow_relogin=allow_relogin, allow_takeover=allow_takeover)

        if "My Bookings" in xml and "Reservation Status" in xml:
            return xml

        home_tab = find_node_center(xml, desc="homeTab")
        if home_tab and "Golf Lesson" not in xml:
            self.adb.tap(*home_tab, wait_s=1.5)
            xml = self.adb.dump_xml()

        if "My Bookings" in xml and "Reservation Status" in xml:
            return xml

        golf_btn = find_node_center(xml, text="Golf Booking")
        if golf_btn is None:
            shot = self.adb.screenshot(self.artifacts_dir / "debug_missing_golf_booking.png")
            (self.artifacts_dir / "debug_missing_golf_booking.xml").write_text(xml, encoding="utf-8")
            raise RuntimeError(
                f"Could not locate 'Golf Booking' on JCKSC Home screen. Is the app logged in? (debug: {shot})"
            )
        self.adb.tap(*golf_btn, wait_s=2.0)
        return self.adb.dump_xml()

    def _sync_my_bookings(self, golf_booking_xml: str) -> Set[date]:
        mb_btn = find_node_center(golf_booking_xml, text="My Bookings")
        if mb_btn is None:
            return set()
        self.adb.tap(*mb_btn, wait_s=2.5)
        mb_xml = self.adb.dump_xml()
        booked_dates: Set[date] = set()
        if "don't have any bookings" not in mb_xml.lower():
            for d_str in _DATE_RE.findall(mb_xml):
                try:
                    booked_dates.add(date.fromisoformat(d_str))
                except ValueError:
                    pass
        back_btn = find_node_center(mb_xml, text="\uf114")
        if back_btn:
            self.adb.tap(*back_btn, wait_s=1.5)
        else:
            self.adb.run("shell", "input", "keyevent", "4")
            time.sleep(1.5)
        return booked_dates

    def _open_reservation_status(self, allow_relogin: bool = True, allow_takeover: bool = False) -> str:
        xml = self.adb.dump_xml()
        if "Reservation Status" in xml and "Tee Time" in xml:
            return xml
        if "My Bookings" not in xml or "Reservation Status" not in xml:
            xml = self._navigate_to_golf_booking(allow_relogin=allow_relogin, allow_takeover=allow_takeover)
        rs_btn = find_node_center(xml, text="Reservation Status")
        if rs_btn is None:
            raise RuntimeError("Could not locate 'Reservation Status' on Golf Booking screen.")
        self.adb.tap(*rs_btn, wait_s=3.5)
        return self.adb.dump_xml()

    def _ensure_course_selected(self, screen_xml: str, course: str) -> str:
        target_label = f"{course} Course" if not course.lower().endswith("course") else course
        if f'text="{target_label}"' in screen_xml:
            return screen_xml

        course_hdr = find_node_center(screen_xml, text="Course")
        tap_xy = (course_hdr[0], course_hdr[1] + 55) if course_hdr else (780, 355)
        self.adb.tap(*tap_xy, wait_s=1.2)
        menu_xml = self.adb.dump_xml()
        opts = parse_dropdown_options(menu_xml)
        if target_label not in opts:
            raise RuntimeError(f"Course option {target_label!r} not found in dropdown: {list(opts.keys())}")
        self.adb.tap(*opts[target_label], wait_s=2.5)
        return self.adb.dump_xml()

    def _effective_latest_minutes_for_scan(self, play_date: date, course: str) -> int:
        course_l = course.strip().lower()
        latest_vals: List[int] = []
        if course_l in {c.strip().lower() for c in self.cfg.booking.target_courses}:
            latest_vals.append(time_to_minutes(self.cfg.booking.latest_time))
        for sub in self._active_subscribers():
            if course_l not in {c.strip().lower() for c in sub.target_courses}:
                continue
            if play_date.weekday() not in sub.allowed_weekdays or play_date in set(sub.exclude_dates):
                continue
            if self.store.is_date_ignored(f"sub:{sub.id}|{play_date.isoformat()}"):
                continue
            _, end_t = sub.time_window_for_date(play_date)
            latest_vals.append(time_to_minutes(end_t))
        return max(latest_vals) if latest_vals else time_to_minutes(self.cfg.booking.latest_time)

    def _scan_date_slots_with_scroll(
        self,
        screen_xml: str,
        play_date: date,
        course: str,
    ) -> Tuple[str, List[TeeSlot], List[TeeSlot], Optional[str], Dict[str, str], str]:
        """Parse visible tee times and scroll down only if any active profile needs times below the viewport."""
        latest_min = self._effective_latest_minutes_for_scan(play_date, course)
        max_scrolls = max(0, int(self.cfg.driver.max_slot_scrolls))
        active_subs = self._active_subscribers()
        merged: Dict[str, TeeSlot] = {}
        last_upd = ""
        shot_path: Optional[str] = None
        sub_shots: Dict[str, str] = {}
        current_xml = screen_xml
        d_str = play_date.isoformat()

        for step in range(max_scrolls + 1):
            upd, page_slots = parse_reservation_status_xml(current_xml, play_date, course)
            if upd and not last_upd:
                last_upd = upd
            before_count = len(merged)
            for s in page_slots:
                merged[s.tee_time] = s

            page_shot: Optional[str] = None
            if shot_path is None and filter_matching_slots(page_slots, self.cfg):
                stamp = datetime.now(HKT).strftime("%Y%m%d_%H%M%S")
                page_shot = self.adb.screenshot(
                    self.artifacts_dir / f"open_{d_str}_{course}_{stamp}.png"
                )
                shot_path = page_shot

            for sub in active_subs:
                if sub.id not in sub_shots and filter_matching_slots_for_subscriber(page_slots, sub):
                    if page_shot is None:
                        stamp = datetime.now(HKT).strftime("%Y%m%d_%H%M%S")
                        page_shot = self.adb.screenshot(
                            self.artifacts_dir / f"open_{d_str}_{course}_{stamp}_p{step}.png"
                        )
                    sub_shots[sub.id] = page_shot

            max_seen = max((s.minutes_from_midnight for s in merged.values()), default=-1)
            if max_seen >= latest_min:
                break
            if step > 0 and len(merged) == before_count:
                break
            if step == max_scrolls:
                break

            x1, y1, x2, y2 = find_scrollview_swipe_coords(current_xml)
            self.adb.swipe(x1, y1, x2, y2, duration_ms=350, wait_s=0.9)
            current_xml = self.adb.dump_xml()

        all_slots = sorted(merged.values(), key=lambda s: s.minutes_from_midnight)
        matching = filter_matching_slots(all_slots, self.cfg)
        return last_upd, all_slots, matching, shot_path, sub_shots, current_xml

    def _dispatch_subscriber_alerts(
        self,
        play_date: date,
        course: str,
        all_slots: Sequence[TeeSlot],
        last_update: str,
        sub_shots: Dict[str, str],
        now_ts: float,
    ) -> int:
        """Evaluate & dispatch isolated alerts for all enabled friend subscribers. Never affects owner state."""
        sent_count = 0
        d_str = play_date.isoformat()
        cooldown_s = float(self.cfg.schedule.alert_cooldown_minutes * 60)
        alert_once = bool(self.cfg.schedule.alert_once_while_open)

        for sub in self._active_subscribers():
            if course.strip().lower() not in {c.strip().lower() for c in sub.target_courses}:
                continue
            if play_date.weekday() not in sub.allowed_weekdays or play_date in set(sub.exclude_dates):
                continue

            start_t, end_t = sub.time_window_for_date(play_date)
            start_m, end_m = time_to_minutes(start_t), time_to_minutes(end_t)
            newly_opened: Set[str] = set()
            for s in all_slots:
                if not (start_m <= s.minutes_from_midnight <= end_m):
                    continue
                scoped_key = f"sub:{sub.id}|{d_str}|{course}|{s.tee_time}"
                is_open_now = s.available_spots >= sub.players
                if self.store.update_slot_state(scoped_key, is_open_now, s.available_spots, now_ts):
                    newly_opened.add(scoped_key)

            if self.store.get_profile_paused_until(sub.id) > now_ts:
                continue
            if self.store.is_date_ignored(f"sub:{sub.id}|{d_str}"):
                continue

            sub_matches = filter_matching_slots_for_subscriber(all_slots, sub)
            if not sub_matches:
                continue

            fresh: List[TeeSlot] = []
            for s in sub_matches:
                scoped_key = f"sub:{sub.id}|{d_str}|{course}|{s.tee_time}"
                if self.store.is_slot_ignored(scoped_key):
                    continue
                if alert_once and scoped_key not in newly_opened:
                    continue
                if self.store.should_alert_slot(scoped_key, now_ts, cooldown_s):
                    fresh.append(s)

            if not fresh:
                continue

            best = fresh[0]
            spot_word = "spot" if best.available_spots == 1 else "spots"
            summary_list = ", ".join(f"{s.tee_time} ({s.available_spots} open)" for s in fresh)
            ntfy_actions = self.notifier.build_slot_ntfy_actions(
                play_date=play_date,
                course=best.course,
                tee_times=[s.tee_time for s in fresh],
                pause_minutes=30,
                cmd_topic_override=sub.effective_ntfy_cmd_topic,
                actions_enabled_override=sub.ntfy_actions_enabled,
            )
            payload = AlertPayload(
                status="spot_open",
                play_date=play_date,
                course=best.course,
                tee_time=best.tee_time,
                players=sub.players,
                message=(
                    f"{best.course} {play_date.strftime('%a %d %b')}: {summary_list}. "
                    f"Open JCKSC -> New Booking NOW! ({last_update})"
                ),
                screenshot_path=sub_shots.get(sub.id),
                ntfy_actions=ntfy_actions,
            )
            headline = f"OPEN: {play_date.strftime('%a %d %b')} - {best.course} {best.tee_time} ({best.available_spots} {spot_word})"
            if self.notifier.send_ntfy_only(
                headline,
                payload,
                topic=sub.ntfy_topic,
                actions_enabled=sub.ntfy_actions_enabled,
            ):
                sent_count += 1
                logger.info("Sent isolated alert to subscriber '%s' for %s %s %s", sub.id, d_str, course, summary_list)
                for s in fresh:
                    self.store.mark_slot_alerted(f"sub:{sub.id}|{d_str}|{course}|{s.tee_time}", now_ts)
        return sent_count

    def scan_once(
        self,
        now_hkt: Optional[datetime] = None,
        sync_my_bookings: bool = True,
        send_alerts: bool = True,
        include_today: bool = False,
        explicit_dates: Optional[List[date]] = None,
        allow_relogin: bool = True,
        allow_takeover: Optional[bool] = None,
    ) -> List[DateScanReport]:
        """Run one complete scan of Reservation Status across all configured courses and eligible dates."""
        now = now_hkt or datetime.now(HKT)
        rules = self.cfg.booking
        takeover_ok = self.cfg.schedule.allow_session_takeover if allow_takeover is None else allow_takeover
        self._prune_old_artifacts()
        self.process_remote_commands()

        if self._emu_mgr is not None:
            self._emu_mgr.start()

        reports: List[DateScanReport] = []
        try:
            if rules.ignore_existing_bookings:
                booked_weeks: Set[str] = set()
            else:
                booked_weeks = self.store.get_booked_weeks(max_per_week=rules.max_bookings_per_week)
                if sync_my_bookings:
                    gb_xml = self._navigate_to_golf_booking(
                        allow_relogin=allow_relogin, allow_takeover=takeover_ok
                    )
                    for ld in self._sync_my_bookings(gb_xml):
                        wk = iso_week_key(ld)
                        if wk not in booked_weeks and ld.weekday() in rules.allowed_weekdays:
                            self.store.record_confirmed_booking(
                                play_date=ld,
                                course=rules.target_courses[0],
                                tee_time="MANUAL",
                                players=rules.players,
                                max_per_week=rules.max_bookings_per_week,
                            )
                            booked_weeks.add(wk)

            active_subs = self._active_subscribers()
            if explicit_dates is not None:
                target_dates = list(explicit_dates)
            else:
                ignored_dates = self.store.get_ignored_dates()
                owner_dates = [
                    d
                    for d in candidate_play_dates(now.date(), rules, booked_weeks, include_today=include_today)
                    if d not in ignored_dates
                ]
                date_set = set(owner_dates)
                start_offset = 0 if include_today else 1
                for sub in active_subs:
                    sub_excl = set(sub.exclude_dates)
                    for delta in range(start_offset, rules.advance_days + 1):
                        d_cand = now.date() + timedelta(days=delta)
                        if (
                            d_cand.weekday() in sub.allowed_weekdays
                            and d_cand not in sub_excl
                            and not self.store.is_date_ignored(f"sub:{sub.id}|{d_cand.isoformat()}")
                        ):
                            date_set.add(d_cand)
                target_dates = sorted(date_set)
            if not target_dates:
                logger.info("No eligible (non-skipped) target dates to scan.")
                return reports

            all_courses: List[str] = []
            seen_courses = set()
            for c in list(rules.target_courses) + [sc for sub in active_subs for sc in sub.target_courses]:
                if c.strip().lower() not in seen_courses:
                    seen_courses.add(c.strip().lower())
                    all_courses.append(c)

            screen_xml = self._open_reservation_status(allow_relogin=allow_relogin, allow_takeover=takeover_ok)

            for course in all_courses:
                screen_xml = self._ensure_course_selected(screen_xml, course)

                for play_date in target_dates:
                    d_str = play_date.isoformat()
                    if f'text="{d_str}"' not in screen_xml:
                        date_hdr = find_node_center(screen_xml, text="Date")
                        tap_xy = (date_hdr[0] + 60, date_hdr[1] + 55) if date_hdr else (260, 355)
                        self.adb.tap(*tap_xy, wait_s=1.2)
                        menu_xml = self.adb.dump_xml()
                        opts = parse_dropdown_options(menu_xml)
                        if d_str not in opts:
                            logger.info("Date %s not in Reservation Status dropdown yet.", d_str)
                            self.adb.run("shell", "input", "keyevent", "4")
                            time.sleep(1.0)
                            continue
                        self.adb.tap(*opts[d_str], wait_s=2.5)
                        screen_xml = self.adb.dump_xml()

                    last_upd, all_slots, matching, shot_path, sub_shots, screen_xml = self._scan_date_slots_with_scroll(
                        screen_xml, play_date, course
                    )
                    scan_ts = time.time()
                    newly_opened = self._record_window_slot_states(play_date, course, all_slots, scan_ts)

                    if matching and send_alerts:
                        if self._alert_open_slots(
                            play_date,
                            matching,
                            last_upd,
                            shot_path,
                            newly_opened_keys=newly_opened,
                        ):
                            self._alerted_in_last_scan = True

                    if send_alerts and active_subs:
                        self._dispatch_subscriber_alerts(
                            play_date,
                            course,
                            all_slots,
                            last_upd,
                            sub_shots,
                            scan_ts,
                        )

                    reports.append(
                        DateScanReport(
                            play_date=play_date,
                            course=course,
                            last_update=last_upd,
                            all_slots=all_slots,
                            matching_slots=matching,
                            screenshot_path=shot_path,
                        )
                    )
            return reports
        finally:
            if self._emu_mgr is not None:
                self._emu_mgr.stop()

    def _alert_open_slots(
        self,
        play_date: date,
        matching: List[TeeSlot],
        last_update: str,
        screenshot_path: Optional[str],
        newly_opened_keys: Optional[Set[str]] = None,
    ) -> bool:
        d_str = play_date.isoformat()
        if self.store.is_date_ignored(d_str):
            logger.info("Date %s was skipped by user -> suppressing alert.", d_str)
            return False

        now_ts = time.time()
        cooldown_s = float(self.cfg.schedule.alert_cooldown_minutes * 60)
        alert_once = bool(self.cfg.schedule.alert_once_while_open)
        fresh: List[TeeSlot] = []
        for s in matching:
            key = f"{d_str}|{s.course}|{s.tee_time}"
            if self.store.is_slot_ignored(key):
                logger.info("Slot %s was ignored by user -> suppressing alert.", key)
                continue
            if alert_once and newly_opened_keys is not None and key not in newly_opened_keys:
                logger.info("Slot %s is still open from previous scan -> staying quiet.", key)
                continue
            if self.store.should_alert_slot(key, now_ts, cooldown_s):
                fresh.append(s)

        if not fresh:
            return False

        best = fresh[0]
        spot_word = "spot" if best.available_spots == 1 else "spots"
        summary_list = ", ".join(f"{s.tee_time} ({s.available_spots} open)" for s in fresh)
        ntfy_actions = self.notifier.build_slot_ntfy_actions(
            play_date=play_date,
            course=best.course,
            tee_times=[s.tee_time for s in fresh],
            pause_minutes=30,
        )
        payload = AlertPayload(
            status="spot_open",
            play_date=play_date,
            course=best.course,
            tee_time=best.tee_time,
            players=self.cfg.booking.players,
            message=(
                f"{best.course} {play_date.strftime('%a %d %b')}: {summary_list}. "
                f"Open JCKSC -> New Booking NOW! ({last_update})"
            ),
            screenshot_path=screenshot_path,
            ntfy_actions=ntfy_actions,
        )
        self.store.record_alert(payload)
        headline = f"OPEN: {play_date.strftime('%a %d %b')} - {best.course} {best.tee_time} ({best.available_spots} {spot_word})"
        self.notifier.send(headline, payload)
        for s in fresh:
            self.store.mark_slot_alerted(f"{d_str}|{s.course}|{s.tee_time}", now_ts)
        return True

    def run_forever(self) -> None:
        logger.info(
            "Starting KSC Tee Monitor | Courses=%s | Window=%s-%s | Hours=%s-%s HKT | AllowTakeover=%s",
            ", ".join(self.cfg.booking.target_courses),
            self.cfg.booking.earliest_time,
            self.cfg.booking.latest_time,
            self.cfg.schedule.operating_hours_start,
            self.cfg.schedule.operating_hours_end,
            self.cfg.schedule.allow_session_takeover,
        )
        consecutive_failures = 0
        watchdog_alerted = False
        while True:
            try:
                self._maybe_reload_config()
                self.process_remote_commands()
                now = datetime.now(HKT)
                paused_until = self.store.get_paused_until()
                if paused_until > time.time():
                    rem_s = paused_until - time.time()
                    logger.info("Monitor paused by user action for %.1f more min.", rem_s / 60.0)
                    self._sleep_with_command_polling(min(rem_s, 60.0))
                    continue

                if not is_within_operating_hours(now, self.cfg.schedule):
                    logger.debug("Outside monitor hours (%s HKT). Sleeping 300s.", now.strftime("%H:%M:%S"))
                    self._sleep_with_command_polling(300)
                    continue

                self._alerted_in_last_scan = False
                reports = self.scan_once(
                    now_hkt=now,
                    allow_relogin=True,
                    allow_takeover=self.cfg.schedule.allow_session_takeover,
                )
                if watchdog_alerted:
                    self.notifier.send(
                        "Monitor Recovered",
                        AlertPayload(
                            status="watchdog_recovered",
                            message="KSC Tee-Time Monitor recovered and completed a clean scan.",
                        ),
                    )
                    watchdog_alerted = False
                consecutive_failures = 0

                total_matches = sum(len(r.matching_slots) for r in reports)
                logger.info("Scan finished: checked %d course-date(s), %d matching open slot(s).", len(reports), total_matches)

                if self._alerted_in_last_scan and self.cfg.schedule.post_alert_pause_minutes > 0:
                    pause_s = self.cfg.schedule.post_alert_pause_minutes * 60
                    logger.info(
                        "Alert dispatched -> pausing %d min so you can book undisturbed on your phone.",
                        self.cfg.schedule.post_alert_pause_minutes,
                    )
                    self._sleep_with_command_polling(pause_s)
                    continue

                booked_weeks = (
                    set()
                    if self.cfg.booking.ignore_existing_bookings
                    else self.store.get_booked_weeks(max_per_week=self.cfg.booking.max_bookings_per_week)
                )
                hot = is_in_hot_cancellation_window(now, self.cfg.booking, booked_weeks)
                sleep_s = self.cfg.schedule.hot_window_poll_seconds if hot else self.cfg.schedule.poll_interval_seconds
                self._sleep_with_command_polling(sleep_s)
            except SessionKickedOutError as exc:
                pause_m = self.cfg.schedule.session_kicked_pause_minutes
                logger.info("Phone session is active (%s) -> backing off %d min.", exc, pause_m)
                time.sleep(max(60, pause_m * 60))
            except KeyboardInterrupt:
                logger.info("Monitor stopped by user.")
                break
            except Exception as exc:
                consecutive_failures += 1
                logger.exception("Monitor scan error (#%d): %s", consecutive_failures, exc)
                threshold = self.cfg.schedule.failure_alert_threshold
                if threshold > 0 and consecutive_failures >= threshold and not watchdog_alerted:
                    self.notifier.send(
                        f"Monitor Error ({consecutive_failures}x in a row)",
                        AlertPayload(
                            status="watchdog_error",
                            message=f"Last error: {exc}. Run `ksc-monitor doctor` or check logs.",
                        ),
                    )
                    watchdog_alerted = True
                time.sleep(60)
