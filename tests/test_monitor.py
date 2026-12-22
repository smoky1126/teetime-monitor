from __future__ import annotations

import os
import tempfile
import time
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

import yaml

from ksc_monitor.cli import _parse_courses_input, run_doctor_checks
from ksc_monitor.config import (
    AppConfig,
    BookingRules,
    Credentials,
    DriverConfig,
    NotificationConfig,
    ScheduleConfig,
    StorageConfig,
    load_config,
)
from ksc_monitor.models import AlertPayload, HKT, SessionKickedOutError, TeeSlot, iso_week_key
from ksc_monitor.monitor import (
    ReservationStatusMonitor,
    escape_adb_input_text,
    filter_matching_slots,
    find_google_save_password_dismiss,
    find_login_form_controls,
    find_node_center,
    find_scrollview_swipe_coords,
    find_session_popup_ok,
    find_takeover_dialog_buttons,
    parse_dropdown_options,
    parse_reservation_status_xml,
)
from ksc_monitor.notifier import Notifier, _sanitize_header
from ksc_monitor.planner import candidate_play_dates, is_in_hot_cancellation_window, is_within_operating_hours
from ksc_monitor.store import StateStore

SAMPLE_GRID_XML = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node class="android.widget.TextView" text="Last update: 2026-12-15 10:15:00" bounds="[300,440][780,490]" />
  <node class="android.widget.ScrollView" bounds="[0,581][1080,2193]">
    <node class="android.view.ViewGroup" bounds="[26,581][1054,2193]">
      <node class="android.view.ViewGroup" bounds="[283,581][1054,646]">
        <node class="android.widget.TextView" text="18-hole" bounds="[599,585][738,642]" />
      </node>
      <node class="android.widget.TextView" text="07:30" bounds="[101,651][207,708]" />
      <node class="android.view.ViewGroup" bounds="[283,647][476,713]"><node class="android.widget.TextView" text="X" bounds="[366,651][393,708]" /></node>
      <node class="android.view.ViewGroup" bounds="[476,647][668,713]"><node class="android.widget.TextView" text="X" bounds="[559,651][586,708]" /></node>
      <node class="android.view.ViewGroup" bounds="[668,647][861,713]"><node class="android.widget.TextView" text="X" bounds="[751,651][778,708]" /></node>
      <node class="android.view.ViewGroup" bounds="[861,647][1054,713]"><node class="android.widget.TextView" text="X" bounds="[944,651][971,708]" /></node>

      <node class="android.widget.TextView" text="07:39" bounds="[101,716][207,773]" />
      <node class="android.view.ViewGroup" bounds="[283,713][476,779]"><node class="android.widget.TextView" text="X" bounds="[366,716][393,773]" /></node>
      <node class="android.view.ViewGroup" bounds="[476,713][668,779]"><node class="android.widget.TextView" text="X" bounds="[559,716][586,773]" /></node>
      <node class="android.view.ViewGroup" bounds="[668,713][861,779]"><node class="android.widget.TextView" text="X" bounds="[751,716][778,773]" /></node>
      <node class="android.view.ViewGroup" bounds="[861,713][1054,779]" />

      <node class="android.widget.TextView" text="07:48" bounds="[101,782][207,839]" />
      <node class="android.view.ViewGroup" bounds="[283,779][476,845]"><node class="android.widget.TextView" text="X" bounds="[366,782][393,839]" /></node>
      <node class="android.view.ViewGroup" bounds="[476,779][668,845]"><node class="android.widget.TextView" text="X" bounds="[559,782][586,839]" /></node>
      <node class="android.view.ViewGroup" bounds="[668,779][861,845]" />
      <node class="android.view.ViewGroup" bounds="[861,779][1054,845]" />

      <node class="android.widget.TextView" text="08:33" bounds="[101,1110][207,1167]" />
      <node class="android.view.ViewGroup" bounds="[283,1106][476,1172]" />
      <node class="android.view.ViewGroup" bounds="[476,1106][668,1172]" />
      <node class="android.view.ViewGroup" bounds="[668,1106][861,1172]" />
      <node class="android.view.ViewGroup" bounds="[861,1106][1054,1172]" />
    </node>
  </node>
</hierarchy>
"""


class TestKscMonitor(unittest.TestCase):
    def test_parses_grid_and_prioritizes_0748_before_0739(self) -> None:
        play_date = date(2026, 12, 15)
        last_upd, slots = parse_reservation_status_xml(SAMPLE_GRID_XML, play_date, "South")
        self.assertEqual(last_upd, "Last update: 2026-12-15 10:15:00")
        self.assertEqual({s.tee_time: s.available_spots for s in slots}, {"07:30": 0, "07:39": 1, "07:48": 2, "08:33": 4})

        cfg = AppConfig(
            base_dir=Path("/tmp"),
            booking=BookingRules(course="South", players=1, earliest_time="07:30", latest_time="07:48"),
            driver=DriverConfig(),
            schedule=ScheduleConfig(),
            storage=StorageConfig(),
            notifications=NotificationConfig(),
            credentials=Credentials(),
        )
        matched = filter_matching_slots(slots, cfg)
        self.assertEqual([s.tee_time for s in matched], ["07:48", "07:39"])

    def test_distinguishes_takeover_dialog_from_passive_logged_out_notice(self) -> None:
        takeover_xml = """<hierarchy>
            <node class="android.widget.TextView" text="You have logged in with another device. Do you want to log in?" bounds="[100,900][980,1000]" />
            <node class="android.widget.Button" text="CANCEL" bounds="[500,1100][700,1200]" />
            <node class="android.widget.Button" text="OK" bounds="[750,1100][950,1200]" />
        </hierarchy>"""
        self.assertIsNone(find_session_popup_ok(takeover_xml))
        self.assertEqual(find_takeover_dialog_buttons(takeover_xml), ((600, 1150), (850, 1150)))

        passive_xml = """<hierarchy>
            <node class="android.widget.TextView" text="You are logged out because your account has been logged in with another device." bounds="[100,900][980,1000]" />
            <node class="android.widget.Button" text="OK" bounds="[400,1100][680,1200]" />
        </hierarchy>"""
        self.assertIsNone(find_takeover_dialog_buttons(passive_xml))
        self.assertEqual(find_session_popup_ok(passive_xml), (540, 1150))

        gpm_xml = """<hierarchy>
            <node text="Save password to Google Password Manager?" bounds="[100,800][980,900]" />
            <node text="Never" bounds="[100,2000][300,2100]" />
        </hierarchy>"""
        self.assertEqual(find_google_save_password_dismiss(gpm_xml), (200, 2050))

    def test_login_form_controls_and_escaping(self) -> None:
        login_xml = """<hierarchy>
            <node class="android.widget.EditText" text="Email" bounds="[100,700][980,820]" />
            <node class="android.widget.EditText" text="Password" bounds="[100,860][980,980]" />
            <node class="android.widget.TextView" text="Log In" bounds="[200,1050][880,1170]" />
        </hierarchy>"""
        self.assertEqual(find_login_form_controls(login_xml), ((540, 760), (540, 920), (540, 1110)))
        self.assertEqual(escape_adb_input_text("user@example.com"), "user@example.com")
        self.assertEqual(escape_adb_input_text("a b$1!"), r"a%sb\$1\!")

    def test_dropdown_and_node_center(self) -> None:
        xml = """<hierarchy>
            <node resource-id="android:id/text1" text="South Course" bounds="[70,1303][1010,1444]" />
            <node resource-id="android:id/text1" text="2026-12-18" bounds="[70,809][1010,950]" />
        </hierarchy>"""
        self.assertEqual(parse_dropdown_options(xml)["South Course"], (540, 1373))
        self.assertEqual(find_node_center(xml, text="2026-12-18"), (540, 879))

    def test_default_config_and_operating_hours(self) -> None:
        cfg_path = Path(__file__).resolve().parent.parent / "config" / "config.yaml"
        cfg = load_config(str(cfg_path))
        self.assertFalse(cfg.schedule.allow_session_takeover)
        self.assertTrue(cfg.booking.ignore_existing_bookings)
        self.assertEqual(cfg.booking.allowed_weekdays, [0, 1, 2, 3, 4, 5, 6])
        self.assertFalse(is_within_operating_hours(datetime(2026, 12, 15, 9, 30, tzinfo=HKT), cfg.schedule))
        self.assertTrue(is_within_operating_hours(datetime(2026, 12, 15, 11, 0, tzinfo=HKT), cfg.schedule))
        self.assertFalse(is_within_operating_hours(datetime(2026, 12, 15, 20, 5, tzinfo=HKT), cfg.schedule))

    def test_candidate_dates_hot_window_and_store_dedup(self) -> None:
        rules = BookingRules(allowed_weekdays=[0, 1, 2, 3, 4, 5, 6], exclude_dates=[date(2026, 12, 17)])
        dates = candidate_play_dates(date(2026, 12, 15), rules, booked_weeks=set())
        self.assertNotIn(date(2026, 12, 17), dates)
        self.assertEqual(len(dates), 6)
        self.assertTrue(is_in_hot_cancellation_window(datetime(2026, 12, 15, 12, 0, tzinfo=HKT), rules, set()))

        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "monitor.db")
            key = "2026-12-18|South|07:48"
            t0 = time.time()
            self.assertTrue(store.should_alert_slot(key, t0, 1800))
            store.mark_slot_alerted(key, t0)
            self.assertFalse(store.should_alert_slot(key, t0 + 60, 1800))
            self.assertTrue(store.should_alert_slot(key, t0 + 1801, 1800))
            store.record_alert(AlertPayload(status="spot_open", play_date=date(2026, 12, 18), course="South", tee_time="07:48", message="open"))
            self.assertEqual(len(store.list_alerts()), 1)

    def test_defer_relogin_raises_without_touching_adb(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(
                base_dir=Path(tmp),
                booking=BookingRules(),
                driver=DriverConfig(on_demand_emulator=False),
                schedule=ScheduleConfig(),
                storage=StorageConfig(db_path=str(Path(tmp) / "m.db"), artifacts_dir=str(Path(tmp) / "art")),
                notifications=NotificationConfig(),
                credentials=Credentials("u", "p"),
            )
            mon = ReservationStatusMonitor(cfg, StateStore(Path(cfg.storage.db_path)), Notifier(cfg.notifications), manage_emulator=False)
            login_xml = """<hierarchy>
                <node class="android.widget.EditText" text="Email" bounds="[100,700][980,820]" />
                <node class="android.widget.EditText" text="Password" bounds="[100,860][980,980]" />
                <node class="android.widget.TextView" text="Log In" bounds="[200,1050][880,1170]" />
            </hierarchy>"""
            with self.assertRaises(SessionKickedOutError):
                mon._ensure_logged_in(login_xml, allow_relogin=False)

    def test_multi_course_config_and_filtering(self) -> None:
        self.assertEqual(_parse_courses_input("All"), ["South", "North", "East"])
        self.assertEqual(_parse_courses_input("south, north"), ["South", "North"])
        rules = BookingRules(courses=["South", "North"], players=1, earliest_time="07:30", latest_time="08:00")
        self.assertEqual(rules.target_courses, ["South", "North"])
        cfg = AppConfig(
            base_dir=Path("/tmp"),
            booking=rules,
            driver=DriverConfig(),
            schedule=ScheduleConfig(),
            storage=StorageConfig(),
            notifications=NotificationConfig(),
            credentials=Credentials(),
        )
        d = date(2026, 12, 18)
        slots = [
            TeeSlot(d, "South", "07:48", 1),
            TeeSlot(d, "North", "07:39", 2),
            TeeSlot(d, "East", "07:48", 4),
        ]
        matched = filter_matching_slots(slots, cfg)
        self.assertEqual([(s.course, s.tee_time) for s in matched], [("South", "07:48"), ("North", "07:39")])

    def test_scroll_scanning_skips_scroll_for_morning_and_scrolls_for_afternoon(self) -> None:
        afternoon_xml = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
        <hierarchy rotation="0">
          <node class="android.widget.ScrollView" bounds="[0,581][1080,2193]">
            <node class="android.view.ViewGroup" bounds="[26,581][1054,2193]">
              <node class="android.widget.TextView" text="13:30" bounds="[101,651][207,708]" />
              <node class="android.view.ViewGroup" bounds="[283,647][476,713]"><node class="android.widget.TextView" text="X" bounds="[366,651][393,708]" /></node>
              <node class="android.view.ViewGroup" bounds="[476,647][668,713]" />
              <node class="android.view.ViewGroup" bounds="[668,647][861,713]" />
              <node class="android.view.ViewGroup" bounds="[861,647][1054,713]" />
            </node>
          </node>
        </hierarchy>"""

        self.assertEqual(find_scrollview_swipe_coords(SAMPLE_GRID_XML), (540, 1870, 540, 935))

        with tempfile.TemporaryDirectory() as tmp:
            # 1) Morning window: 07:30-07:48 already visible on page 1 -> 0 swipes!
            cfg_am = AppConfig(
                base_dir=Path(tmp),
                booking=BookingRules(courses=["South"], earliest_time="07:30", latest_time="07:48"),
                driver=DriverConfig(on_demand_emulator=False, max_slot_scrolls=5),
                schedule=ScheduleConfig(),
                storage=StorageConfig(db_path=str(Path(tmp) / "m.db"), artifacts_dir=str(Path(tmp) / "art")),
                notifications=NotificationConfig(),
                credentials=Credentials(),
            )
            mon_am = ReservationStatusMonitor(cfg_am, StateStore(Path(cfg_am.storage.db_path)), Notifier(cfg_am.notifications), manage_emulator=False)
            swipes_am = []
            mon_am.adb.swipe = lambda *a, **kw: swipes_am.append(a)  # type: ignore
            mon_am.adb.screenshot = lambda dest: str(dest)  # type: ignore
            _, _, matches_am, _, _, _ = mon_am._scan_date_slots_with_scroll(SAMPLE_GRID_XML, date(2026, 12, 18), "South")
            self.assertEqual(len(swipes_am), 0)
            self.assertEqual([s.tee_time for s in matches_am], ["07:48", "07:39"])

            # 2) Afternoon window: 13:00-13:30 requires scrolling -> swipes once and stops immediately upon reaching 13:30!
            cfg_pm = AppConfig(
                base_dir=Path(tmp),
                booking=BookingRules(courses=["South"], earliest_time="13:00", latest_time="13:30", preferred_times=["13:30"]),
                driver=DriverConfig(on_demand_emulator=False, max_slot_scrolls=5),
                schedule=ScheduleConfig(),
                storage=StorageConfig(db_path=str(Path(tmp) / "m2.db"), artifacts_dir=str(Path(tmp) / "art2")),
                notifications=NotificationConfig(),
                credentials=Credentials(),
            )
            mon_pm = ReservationStatusMonitor(cfg_pm, StateStore(Path(cfg_pm.storage.db_path)), Notifier(cfg_pm.notifications), manage_emulator=False)
            swipes_pm = []
            mon_pm.adb.swipe = lambda *a, **kw: swipes_pm.append(a)  # type: ignore
            mon_pm.adb.dump_xml = lambda: afternoon_xml  # type: ignore
            mon_pm.adb.screenshot = lambda dest: str(dest)  # type: ignore
            _, all_pm, matches_pm, shot_pm, _, _ = mon_pm._scan_date_slots_with_scroll(SAMPLE_GRID_XML, date(2026, 12, 18), "South")
            self.assertEqual(len(swipes_pm), 1)
            self.assertEqual([s.tee_time for s in matches_pm], ["13:30"])
            self.assertEqual(matches_pm[0].available_spots, 3)
            self.assertIsNotNone(shot_pm)
            self.assertGreaterEqual(len(all_pm), 5)

    def test_single_combined_ntfy_alert_headers_and_payload(self) -> None:
        self.assertEqual(_sanitize_header("OPEN: Thu — South\n07:48"), "OPEN: Thu - South 07:48")
        with tempfile.TemporaryDirectory() as tmp:
            shot = Path(tmp) / "open_2026-12-18_South.png"
            shot.write_bytes(b"\x89PNG\r\n\x1a\nFAKEPNG")
            notifier = Notifier(NotificationConfig(ntfy_enabled=True, ntfy_topic="test-topic-123"))
            captured_reqs = []

            class DummyResp:
                status = 200
                def __enter__(self): return self
                def __exit__(self, *a): return False

            def fake_urlopen(req, timeout=20):
                captured_reqs.append(req)
                return DummyResp()

            payload = AlertPayload(
                status="spot_open",
                play_date=date(2026, 12, 18),
                course="South",
                tee_time="07:48",
                players=1,
                message="South Fri 18 Dec: 07:48 (2 open). Open JCKSC NOW!",
                screenshot_path=str(shot),
            )
            with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
                channels = notifier.send("OPEN: Fri 18 Dec - South 07:48 (2 spots)", payload)

            self.assertEqual(channels, ["ntfy"])
            # Single combined request (no double-ping!)
            self.assertEqual(len(captured_reqs), 1)
            req = captured_reqs[0]
            self.assertEqual(req.get_method(), "PUT")
            self.assertEqual(req.data, b"\x89PNG\r\n\x1a\nFAKEPNG")
            self.assertEqual(req.get_header("Filename"), "open_2026-12-18_South.png")
            self.assertEqual(req.get_header("Priority"), "5")
            self.assertIn("07:48", req.get_header("Message"))

    def test_auto_reload_config_and_artifact_pruning_and_doctor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            cfg_file = root / "config" / "config.yaml"
            env_file = root / ".env"
            env_file.write_text("NTFY_TOPIC=my-test-topic\nKSC_USERNAME=u\nKSC_PASSWORD=p\n", encoding="utf-8")
            env_file.chmod(0o600)
            cfg_data = {
                "booking": {"courses": ["South"], "earliest_time": "07:30", "latest_time": "07:48", "exclude_dates": []},
                "driver": {"on_demand_emulator": False, "android_device_name": "TEST123"},
                "schedule": {"artifact_retention_days": 7},
                "storage": {"db_path": "data/m.db", "artifacts_dir": "data/art"},
                "notifications": {"ntfy_enabled": True, "gmail_enabled": False},
            }
            cfg_file.write_text(yaml.safe_dump(cfg_data), encoding="utf-8")

            cfg = load_config(str(cfg_file), env_file=str(env_file), override_env=True)
            mon = ReservationStatusMonitor(cfg, StateStore(cfg.resolve_path(cfg.storage.db_path)), Notifier(cfg.notifications), manage_emulator=False)
            self.assertFalse(mon._maybe_reload_config())

            # Modify config.yaml on disk and bump mtime -> auto-reloads cleanly
            cfg_data["booking"]["courses"] = ["South", "North"]
            cfg_data["booking"]["exclude_dates"] = ["2026-12-25"]
            cfg_file.write_text(yaml.safe_dump(cfg_data), encoding="utf-8")
            future_t = time.time() + 5
            os.utime(cfg_file, (future_t, future_t))
            self.assertTrue(mon._maybe_reload_config())
            self.assertEqual(mon.cfg.booking.target_courses, ["South", "North"])
            self.assertEqual(mon.cfg.booking.exclude_dates, [date(2026, 12, 25)])

            # Artifact pruning deletes old PNGs and keeps recent ones
            old_png = mon.artifacts_dir / "open_2026-12-01_South_100000.png"
            new_png = mon.artifacts_dir / "open_2026-12-16_South_100000.png"
            old_png.write_bytes(b"old")
            new_png.write_bytes(b"new")
            old_ts = time.time() - (10 * 86400)
            os.utime(old_png, (old_ts, old_ts))
            removed = mon._prune_old_artifacts()
            self.assertEqual(removed, 1)
            self.assertFalse(old_png.exists())
            self.assertTrue(new_png.exists())

            # Doctor runs cleanly on USB mode config
            checks, _ = run_doctor_checks(str(cfg_file), env_file=str(env_file))
            names = [name for _, name, _ in checks]
            self.assertIn("Python", names)
            self.assertIn("Config", names)
            self.assertIn("Phone Safety", names)
            self.assertIn("ntfy Alerts", names)

    def test_alert_once_while_open_and_interactive_ntfy_buttons(self) -> None:
        import json

        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(
                base_dir=Path(tmp),
                booking=BookingRules(courses=["South"], players=1, earliest_time="07:30", latest_time="07:48"),
                driver=DriverConfig(on_demand_emulator=False),
                schedule=ScheduleConfig(alert_cooldown_minutes=0, alert_once_while_open=True),
                storage=StorageConfig(db_path=str(Path(tmp) / "m.db"), artifacts_dir=str(Path(tmp) / "art")),
                notifications=NotificationConfig(ntfy_enabled=True, ntfy_topic="demo-topic", ntfy_actions_enabled=True),
                credentials=Credentials("u", "p"),
            )
            store = StateStore(Path(cfg.storage.db_path))
            notifier = Notifier(cfg.notifications)
            mon = ReservationStatusMonitor(cfg, store, notifier, manage_emulator=False)
            play_date = date(2026, 12, 22)

            sent = []
            notifier.send = lambda title, payload: (sent.append((title, payload)), ["ntfy"])[1]  # type: ignore

            # Scan 1: 07:48 opens -> alerts once with 3 buttons
            open_slots = [TeeSlot(play_date, "South", "07:30", 0), TeeSlot(play_date, "South", "07:48", 2)]
            newly = mon._record_window_slot_states(play_date, "South", open_slots, 1000.0)
            self.assertTrue(mon._alert_open_slots(play_date, [open_slots[1]], "Last update", None, newly_opened_keys=newly))
            self.assertEqual(len(sent), 1)
            self.assertEqual(len(sent[0][1].ntfy_actions), 3)

            # Scan 2: still open -> silent!
            newly2 = mon._record_window_slot_states(play_date, "South", open_slots, 5000.0)
            self.assertFalse(mon._alert_open_slots(play_date, [open_slots[1]], "Last update", None, newly_opened_keys=newly2))
            self.assertEqual(len(sent), 1)

            # User taps Skip Day -> suppresses date permanently
            ndjson = json.dumps({"id": "c1", "time": 6000, "event": "message", "message": "skip_date|2026-12-22"})

            class DummyResp:
                def read(self): return ndjson.encode("utf-8")
                def __enter__(self): return self
                def __exit__(self, *a): return False

            with mock.patch("urllib.request.urlopen", return_value=DummyResp()):
                applied = mon.process_remote_commands()
            self.assertEqual(len(applied), 1)
            self.assertTrue(store.is_date_ignored("2026-12-22"))

            # Full -> re-open on skipped date -> still muted!
            full_slots = [TeeSlot(play_date, "South", "07:30", 0), TeeSlot(play_date, "South", "07:48", 0)]
            mon._record_window_slot_states(play_date, "South", full_slots, 7000.0)
            newly3 = mon._record_window_slot_states(play_date, "South", open_slots, 7500.0)
            self.assertFalse(mon._alert_open_slots(play_date, [open_slots[1]], "Last update", None, newly_opened_keys=newly3))
            self.assertEqual(len(sent), 1)

    def test_subscriber_isolation_and_weekday_weekend_windows(self) -> None:
        from ksc_monitor.config import SubscriberProfile
        from ksc_monitor.monitor import filter_matching_slots_for_subscriber

        friend = SubscriberProfile(
            id="friend1",
            name="Golf Buddy",
            enabled=True,
            courses=["South"],
            players=1,
            weekday_earliest_time="06:00",
            weekday_latest_time="07:59",
            weekend_earliest_time="06:00",
            weekend_latest_time="09:59",
            ntfy_topic="ksc-golf-friend1-test",
            ntfy_cmd_topic="ksc-cmd-friend1-test",
        )
        tue = date(2026, 12, 22)
        sat = date(2026, 12, 26)
        tue_slots = [TeeSlot(tue, "South", "07:48", 1), TeeSlot(tue, "South", "07:57", 2), TeeSlot(tue, "South", "08:06", 3)]
        sat_slots = [TeeSlot(sat, "South", "07:48", 1), TeeSlot(sat, "South", "09:30", 1), TeeSlot(sat, "South", "10:06", 2)]
        self.assertEqual([s.tee_time for s in filter_matching_slots_for_subscriber(tue_slots, friend)], ["07:48", "07:57"])
        self.assertEqual([s.tee_time for s in filter_matching_slots_for_subscriber(sat_slots, friend)], ["07:48", "09:30"])

        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(
                base_dir=Path(tmp),
                booking=BookingRules(courses=["South"], players=1, earliest_time="07:30", latest_time="07:48"),
                driver=DriverConfig(on_demand_emulator=False),
                schedule=ScheduleConfig(alert_cooldown_minutes=0, alert_once_while_open=True),
                storage=StorageConfig(db_path=str(Path(tmp) / "m.db"), artifacts_dir=str(Path(tmp) / "art")),
                notifications=NotificationConfig(ntfy_enabled=True, ntfy_topic="owner-topic", ntfy_actions_enabled=True),
                credentials=Credentials("u", "p"),
                subscribers=[friend],
            )
            store = StateStore(Path(cfg.storage.db_path))
            notifier = Notifier(cfg.notifications)
            mon = ReservationStatusMonitor(cfg, store, notifier, manage_emulator=False)

            owner_sent = []
            sub_sent = []
            notifier.send = lambda title, payload: (owner_sent.append(title), ["ntfy"])[1]  # type: ignore
            notifier.send_ntfy_only = lambda title, payload, **kw: (sub_sent.append(kw["topic"]), True)[1]  # type: ignore

            mon._apply_remote_command("ignore_slots|2026-12-22|South|07:48", profile_id="friend1")
            mon._apply_remote_command("skip_date|2026-12-22", profile_id="friend1")
            mon._apply_remote_command("pause|30", profile_id="friend1")

            self.assertEqual(store.get_paused_until(), 0.0)
            self.assertNotIn(tue, store.get_ignored_dates())
            self.assertFalse(store.is_slot_ignored("2026-12-22|South|07:48"))

            newly = mon._record_window_slot_states(tue, "South", tue_slots, 1000.0)
            self.assertTrue(mon._alert_open_slots(tue, [tue_slots[0]], "Last update", None, newly_opened_keys=newly))
            self.assertEqual(len(owner_sent), 1)
            self.assertEqual(mon._dispatch_subscriber_alerts(tue, "South", tue_slots, "Last update", {}, 1000.0), 0)
            self.assertEqual(len(sub_sent), 0)

            self.assertGreater(store.purge_subscriber("friend1"), 0)
            self.assertEqual(store.list_ignored_slots(profile_id="friend1"), [])


if __name__ == "__main__":
    unittest.main()
