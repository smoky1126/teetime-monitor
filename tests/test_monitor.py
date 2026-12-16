from __future__ import annotations

import tempfile
import time
import unittest
from datetime import date, datetime
from pathlib import Path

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
from ksc_monitor.models import AlertPayload, HKT, SessionKickedOutError, iso_week_key
from ksc_monitor.monitor import (
    ReservationStatusMonitor,
    escape_adb_input_text,
    filter_matching_slots,
    find_google_save_password_dismiss,
    find_login_form_controls,
    find_node_center,
    find_session_popup_ok,
    find_takeover_dialog_buttons,
    parse_dropdown_options,
    parse_reservation_status_xml,
)
from ksc_monitor.notifier import Notifier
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


if __name__ == "__main__":
    unittest.main()
