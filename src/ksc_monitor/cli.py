from __future__ import annotations

import argparse
import getpass
import logging
import secrets
import sys
from datetime import date, datetime
from pathlib import Path
from typing import List, Optional

import yaml

from .config import load_config
from .models import AlertPayload, HKT
from .monitor import ReservationStatusMonitor
from .notifier import Notifier
from .planner import candidate_play_dates
from .store import StateStore


def _run_init_wizard(base_dir: Path) -> int:
    """Interactive 30-second setup wizard creating config/config.yaml and chmod-600 .env."""
    print("\n=== KSC Tee-Time Monitor — Interactive Setup ===\n")
    course = input("Target course [South / North / East] (default: South): ").strip() or "South"
    earliest = input("Earliest tee time HH:MM (default: 07:30): ").strip() or "07:30"
    latest = input("Latest tee time HH:MM (default: 07:48): ").strip() or "07:48"
    days_choice = input("Days to monitor [all / weekdays] (default: all): ").strip().lower() or "all"
    allowed_days = [0, 1, 2, 3, 4] if days_choice == "weekdays" else [0, 1, 2, 3, 4, 5, 6]

    mode = input("Android runtime [emulator / usb] (default: emulator): ").strip().lower() or "emulator"
    on_demand = mode != "usb"
    device_name = "emulator-5560" if on_demand else (
        input("USB device serial from `adb devices` (e.g. RF8M...): ").strip() or "emulator-5560"
    )

    default_topic = f"ksc-golf-{secrets.token_hex(4)}"
    ntfy_topic = input(f"ntfy topic name (default: {default_topic}): ").strip() or default_topic

    use_gmail = (input("Also enable Gmail backup alerts? [y/N]: ").strip().lower() == "y")
    gmail_addr = ""
    gmail_app_pw = ""
    if use_gmail:
        gmail_addr = input("Your Gmail address: ").strip()
        gmail_app_pw = getpass.getpass("16-letter Google App Password (hidden): ").strip().replace(" ", "")

    print("\nOptional: JCKSC credentials for automatic re-login when your phone is NOT signed in.")
    ksc_user = input("JCKSC Email / KSC ID (leave blank to skip): ").strip()
    ksc_pass = getpass.getpass("JCKSC Password (hidden, leave blank to skip): ").strip() if ksc_user else ""

    cfg_path = base_dir / "config" / "config.yaml"
    with cfg_path.open("r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}

    raw.setdefault("booking", {})
    raw["booking"]["course"] = course
    raw["booking"]["earliest_time"] = earliest
    raw["booking"]["latest_time"] = latest
    raw["booking"]["allowed_weekdays"] = allowed_days
    raw.setdefault("driver", {})
    raw["driver"]["on_demand_emulator"] = on_demand
    raw["driver"]["android_device_name"] = device_name
    raw.setdefault("notifications", {})
    raw["notifications"]["ntfy_enabled"] = True
    raw["notifications"]["gmail_enabled"] = use_gmail

    with cfg_path.open("w", encoding="utf-8") as fh:
        yaml.safe_dump(raw, fh, sort_keys=False)

    env_path = base_dir / ".env"
    env_lines = [
        f"KSC_USERNAME={ksc_user}",
        f"KSC_PASSWORD={ksc_pass}",
        "NTFY_SERVER=https://ntfy.sh",
        f"NTFY_TOPIC={ntfy_topic}",
        f"GMAIL_FROM={gmail_addr}",
        f"GMAIL_TO={gmail_addr}",
        f"GMAIL_APP_PASSWORD={gmail_app_pw}",
    ]
    env_path.write_text("\n".join(env_lines) + "\n", encoding="utf-8")
    env_path.chmod(0o600)

    print("\n=== Setup Saved! ===")
    print(f"  Config:     {cfg_path}")
    print(f"  Secrets:    {env_path} (chmod 600)")
    print(f"  ntfy Topic: {ntfy_topic}")
    print("\nNext steps:")
    print(f"  1. Install the free 'ntfy' app on your phone and subscribe to topic: {ntfy_topic}")
    print("  2. Test push delivery:   python3 -m ksc_monitor test-notify")
    print("  3. Run one live scan:    python3 -m ksc_monitor scan-once")
    print("  4. Start 24/7 monitor:   python3 -m ksc_monitor monitor")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ksc-monitor",
        description="KSC Public Golf Course Tee-Time Availability Monitor (Read-Only + Instant Push Alerts)",
    )
    parser.add_argument("--config", default="config/config.yaml", help="Path to config.yaml")
    parser.add_argument("--env", default=None, help="Optional path to .env file")
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging")

    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="Interactive 30-second setup wizard")

    p_once = sub.add_parser("scan-once", help="Scan live Reservation Status once and alert if a matching spot is open")
    p_once.add_argument("--date", default=None, help="Check a single YYYY-MM-DD date")
    p_once.add_argument("--include-today", action="store_true", help="Also include today's date")
    p_once.add_argument("--no-alerts", action="store_true", help="Print results without sending alerts")
    p_once.add_argument("--keep-emulator", action="store_true", help="Reuse already-running emulator/USB phone")
    p_once.add_argument("--takeover", action="store_true", help="Explicitly take over an active phone session")

    p_mon = sub.add_parser("monitor", help="Run 24/7 availability monitor (sleeps overnight)")
    p_mon.add_argument("--keep-emulator", action="store_true", help="Reuse already-running emulator/USB phone")

    sub.add_parser("status", help="Show active config, target dates, and recent alerts")
    sub.add_parser("test-notify", help="Send a test alert to your configured ntfy / Gmail / WhatsApp channels")

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    cfg_path = Path(args.config).resolve()
    base_dir = cfg_path.parent.parent if cfg_path.parent.name == "config" else cfg_path.parent

    if args.command == "init":
        return _run_init_wizard(base_dir)

    cfg = load_config(args.config, env_file=args.env)
    store = StateStore(cfg.resolve_path(cfg.storage.db_path))
    notifier = Notifier(cfg.notifications)

    if args.command == "scan-once":
        mon = ReservationStatusMonitor(
            cfg, store, notifier, manage_emulator=False if args.keep_emulator else None
        )
        explicit = [date.fromisoformat(args.date)] if args.date else None
        reports = mon.scan_once(
            send_alerts=not args.no_alerts,
            include_today=args.include_today,
            explicit_dates=explicit,
            allow_takeover=True if args.takeover else False,
        )
        for rep in reports:
            match_str = ", ".join(f"{s.tee_time}({s.available_spots})" for s in rep.matching_slots) or "NONE"
            any_open = [f"{s.tee_time}({s.available_spots})" for s in rep.all_slots if s.available_spots > 0]
            print(
                f"{rep.play_date.isoformat()} ({rep.play_date.strftime('%a')}) | {rep.course} | "
                f"Target {cfg.booking.earliest_time}-{cfg.booking.latest_time}: {match_str} | "
                f"All open: {any_open or 'None'} | {rep.last_update}"
            )
            if rep.screenshot_path:
                print(f"  Screenshot: {rep.screenshot_path}")
        return 0

    if args.command == "monitor":
        mon = ReservationStatusMonitor(
            cfg, store, notifier, manage_emulator=False if args.keep_emulator else None
        )
        mon.run_forever()
        return 0

    if args.command == "status":
        now = datetime.now(HKT)
        booked_weeks = (
            set()
            if cfg.booking.ignore_existing_bookings
            else store.get_booked_weeks(max_per_week=cfg.booking.max_bookings_per_week)
        )
        candidates = candidate_play_dates(now.date(), cfg.booking, booked_weeks)
        print(f"Current HKT:      {now.strftime('%Y-%m-%d %H:%M:%S %a')}")
        print(f"Course / MinSpot: {cfg.booking.course} / {cfg.booking.players}+")
        print(f"Time Window:      {cfg.booking.earliest_time}-{cfg.booking.latest_time} (Priority: {', '.join(cfg.booking.preferred_times)})")
        print(f"Operating Hours:  {cfg.schedule.operating_hours_start}-{cfg.schedule.operating_hours_end} HKT")
        print(f"Blackouts:        {cfg.schedule.blackout_windows or 'None'}")
        print(f"Candidate Dates:  {[d.isoformat() + ' (' + d.strftime('%a') + ')' for d in candidates] or 'None'}")
        print("\nRecent Alerts:")
        for a in store.list_alerts(limit=5):
            print(f"  - {a['timestamp_hkt']} | {a['play_date']} {a['tee_time']} {a['course']} | {a['message']}")
        return 0

    if args.command == "test-notify":
        sample = AlertPayload(
            status="test",
            play_date=datetime.now(HKT).date(),
            course=cfg.booking.course,
            tee_time=cfg.booking.primary_preferred_time,
            players=cfg.booking.players,
            message="Test notification from KSC Tee-Time Monitor — alerts are working!",
        )
        channels = notifier.send("Test Notification", sample)
        print(f"Delivered via: {channels or ['log-only']}")
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
