from __future__ import annotations

import argparse
import getpass
import logging
import os
import secrets
import shutil
import stat
import sys
from datetime import date, datetime
from pathlib import Path
from typing import List, Optional, Tuple

import yaml

from .config import load_config
from .models import AlertPayload, HKT, normalize_time_str
from .monitor import ReservationStatusMonitor
from .notifier import Notifier
from .planner import candidate_play_dates
from .store import StateStore


def _parse_courses_input(raw_text: str) -> List[str]:
    cleaned = raw_text.strip()
    if not cleaned:
        return ["South"]
    if cleaned.lower() in {"all", "any", "*"}:
        return ["South", "North", "East"]
    mapping = {"south": "South", "north": "North", "east": "East"}
    out: List[str] = []
    for part in cleaned.split(","):
        p = part.strip()
        if not p:
            continue
        norm = mapping.get(p.lower(), p)
        if norm not in out:
            out.append(norm)
    return out or ["South"]


def _run_init_wizard(base_dir: Path) -> int:
    """Interactive 30-second setup wizard creating config/config.yaml and chmod-600 .env."""
    print("\n=== KSC Tee-Time Monitor — Interactive Setup ===\n")
    course_in = input("Target course(s) [South / North / East / South,North / All] (default: South): ")
    courses = _parse_courses_input(course_in)
    players_raw = input("Minimum open spots to trigger alert [1-4] (default: 1): ").strip() or "1"
    try:
        players = max(1, min(4, int(players_raw)))
    except ValueError:
        players = 1

    earliest = normalize_time_str(input("Earliest tee time HH:MM (default: 07:30): ").strip() or "07:30")
    latest = normalize_time_str(input("Latest tee time HH:MM (default: 07:48): ").strip() or "07:48")
    if earliest == "07:30" and latest == "07:48":
        preferred_times = ["07:48", "07:39", "07:30"]
    elif earliest == latest:
        preferred_times = [earliest]
    else:
        preferred_times = [latest, earliest]

    days_choice = input("Days to monitor [all / weekdays / weekends] (default: all): ").strip().lower() or "all"
    if days_choice == "weekdays":
        allowed_days = [0, 1, 2, 3, 4]
    elif days_choice == "weekends":
        allowed_days = [5, 6]
    else:
        allowed_days = [0, 1, 2, 3, 4, 5, 6]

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
    raw["booking"]["course"] = courses[0]
    raw["booking"]["courses"] = courses
    raw["booking"]["players"] = players
    raw["booking"]["earliest_time"] = earliest
    raw["booking"]["latest_time"] = latest
    raw["booking"]["preferred_times"] = preferred_times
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
    cmd_topic = f"ksc-cmd-{secrets.token_hex(6)}"
    env_lines = [
        f"KSC_USERNAME={ksc_user}",
        f"KSC_PASSWORD={ksc_pass}",
        "NTFY_SERVER=https://ntfy.sh",
        f"NTFY_TOPIC={ntfy_topic}",
        f"NTFY_CMD_TOPIC={cmd_topic}",
        f"GMAIL_FROM={gmail_addr}",
        f"GMAIL_TO={gmail_addr}",
        f"GMAIL_APP_PASSWORD={gmail_app_pw}",
    ]
    env_path.write_text("\n".join(env_lines) + "\n", encoding="utf-8")
    env_path.chmod(0o600)

    print("\n=== Setup Saved! ===")
    print(f"  Config:     {cfg_path}")
    print(f"  Secrets:    {env_path} (chmod 600)")
    print(f"  Courses:    {', '.join(courses)} (min {players} spot(s), {earliest}-{latest})")
    print(f"  ntfy Topic: {ntfy_topic}")
    print("\nNext steps:")
    print(f"  1. Install the free 'ntfy' app on your phone and subscribe to topic: {ntfy_topic}")
    print("  2. Verify environment:   ksc-monitor doctor")
    print("  3. Test push delivery:   ksc-monitor test-notify")
    print("  4. Run one live scan:    ksc-monitor scan-once")
    print("  5. Start 24/7 monitor:   bash scripts/install_service.sh")
    return 0


def run_doctor_checks(config_path: str, env_file: Optional[str] = None) -> Tuple[List[Tuple[str, str, str]], int]:
    """Run environment and configuration preflight checks. Returns ([(status, name, detail)], fail_count)."""
    results: List[Tuple[str, str, str]] = []

    def add(status: str, name: str, detail: str) -> None:
        results.append((status, name, detail))

    py_ok = sys.version_info >= (3, 8)
    add("PASS" if py_ok else "FAIL", "Python", f"{sys.version.split()[0]} ({sys.executable})")

    try:
        cfg = load_config(config_path, env_file=env_file)
        add(
            "PASS",
            "Config",
            f"Loaded {cfg.config_path} | Courses={', '.join(cfg.booking.target_courses)} | {cfg.booking.earliest_time}-{cfg.booking.latest_time}",
        )
    except Exception as exc:
        add("FAIL", "Config", f"Failed to load {config_path}: {exc}")
        return results, 1

    if cfg.schedule.allow_session_takeover:
        add("WARN", "Phone Safety", "allow_session_takeover is True (monitor will kick your phone!). Recommend false.")
    else:
        add("PASS", "Phone Safety", "allow_session_takeover=false (never interrupts your phone session/queue)")

    env_path = cfg.env_path
    if env_path and env_path.exists():
        mode = stat.S_IMODE(env_path.stat().st_mode)
        if mode & 0o077:
            add("WARN", ".env Permissions", f"{env_path} is mode {oct(mode)}; tighten with `chmod 600 {env_path}`")
        else:
            add("PASS", ".env Permissions", f"{env_path} exists (mode {oct(mode)})")
    else:
        add("WARN", ".env File", f"{env_path} not found. Run `ksc-monitor init` to create it.")

    if cfg.credentials.username and cfg.credentials.password:
        add("PASS", "JCKSC Login", "KSC_USERNAME and KSC_PASSWORD configured for safe auto re-login")
    else:
        add("WARN", "JCKSC Login", "KSC_USERNAME/KSC_PASSWORD not set in .env (auto re-login disabled)")

    if cfg.notifications.ntfy_enabled:
        if cfg.notifications.ntfy_topic:
            add("PASS", "ntfy Alerts", f"Enabled (topic configured on {cfg.notifications.ntfy_server})")
        else:
            add("FAIL", "ntfy Alerts", "ntfy_enabled=true but NTFY_TOPIC is empty in .env")
    if cfg.notifications.gmail_enabled:
        if cfg.notifications.gmail_from and cfg.notifications.gmail_to and cfg.notifications.gmail_app_password:
            add("PASS", "Gmail Alerts", f"Enabled ({cfg.notifications.gmail_from} -> {cfg.notifications.gmail_to})")
        else:
            add("FAIL", "Gmail Alerts", "gmail_enabled=true but GMAIL_FROM/TO/APP_PASSWORD missing in .env")
    if not (cfg.notifications.ntfy_enabled or cfg.notifications.gmail_enabled or cfg.notifications.whatsapp_enabled):
        add("WARN", "Notifications", "No alert channels enabled (log-only mode)")

    sdk_root = Path(os.environ.get("ANDROID_HOME", os.path.expanduser("~/Android/Sdk")))
    adb_bin = sdk_root / "platform-tools" / "adb"
    adb_found = str(adb_bin) if adb_bin.exists() else shutil.which("adb")
    if adb_found:
        add("PASS", "ADB", adb_found)
    else:
        add("FAIL", "ADB", "adb not found. Run `bash scripts/setup_android_env.sh` or install Android platform-tools.")

    if cfg.driver.on_demand_emulator:
        java_found = shutil.which("java")
        add("PASS" if java_found else "WARN", "Java", java_found or "java not in PATH (needed by sdkmanager/avdmanager)")

        kvm = Path("/dev/kvm")
        if kvm.exists() and os.access(kvm, os.R_OK | os.W_OK):
            add("PASS", "KVM Virtualization", "/dev/kvm readable & writable")
        elif kvm.exists():
            add("FAIL", "KVM Virtualization", "/dev/kvm exists but lacks r/w permission (fix: `sudo usermod -aG kvm $USER`)")
        else:
            add("FAIL", "KVM Virtualization", "/dev/kvm not found (use a KVM host, or switch to a USB Android phone)")

        emu_bin = sdk_root / "emulator" / "emulator"
        emu_found = str(emu_bin) if emu_bin.exists() else shutil.which("emulator")
        add("PASS" if emu_found else "FAIL", "Android Emulator", emu_found or "emulator binary not found; run `bash scripts/setup_android_env.sh`")

        avd_home = Path(os.environ.get("ANDROID_AVD_HOME", os.path.expanduser("~/.android/avd")))
        avd_ini = avd_home / f"{cfg.driver.android_avd_name}.ini"
        if avd_ini.exists():
            add("PASS", "AVD Profile", f"Found {avd_ini}")
        else:
            add("FAIL", "AVD Profile", f"{avd_ini} missing; run `bash scripts/setup_android_env.sh`")
    else:
        add("PASS", "Android Mode", f"External/USB device mode ({cfg.driver.android_device_name})")

    fails = sum(1 for st, _, _ in results if st == "FAIL")
    return results, fails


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
    sub.add_parser("doctor", help="Check Python, KVM, ADB, AVD, .env, and notification setup")

    p_once = sub.add_parser("scan-once", help="Scan live Reservation Status once and alert if a matching spot is open")
    p_once.add_argument("--date", default=None, help="Check a single YYYY-MM-DD date")
    p_once.add_argument("--include-today", action="store_true", help="Also include today's date")
    p_once.add_argument("--no-alerts", action="store_true", help="Print results without sending alerts")
    p_once.add_argument("--keep-emulator", action="store_true", help="Reuse already-running emulator/USB phone")
    p_once.add_argument("--takeover", action="store_true", help="Explicitly take over an active phone session")

    p_mon = sub.add_parser("monitor", help="Run 24/7 availability monitor (sleeps overnight)")
    p_mon.add_argument("--keep-emulator", action="store_true", help="Reuse already-running emulator/USB phone")

    sub.add_parser("status", help="Show active config, target dates, ignored rules, and recent alerts")
    p_unig = sub.add_parser("unignore", help="Undo ignored slot(s) or skipped date(s) tapped from phone buttons")
    p_unig.add_argument("--all", action="store_true", help="Clear all ignored slots and skipped dates")
    p_unig.add_argument("--date", default=None, help="Un-skip a specific YYYY-MM-DD date")
    p_unig.add_argument("--slot", default=None, help="Un-ignore a specific slot key (YYYY-MM-DD|Course|HH:MM)")
    p_sub = sub.add_parser("subscriber", help="Manage isolated friend alert profiles (list / disable / enable / remove / test)")
    p_sub.add_argument("action", choices=["list", "disable", "enable", "remove", "test"])
    p_sub.add_argument("sub_id", nargs="?", default=None, help="Subscriber ID (e.g. friend1)")
    sub.add_parser("test-notify", help="Send a test alert (with interactive buttons) to your configured channels")

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    cfg_path = Path(args.config).resolve()
    base_dir = cfg_path.parent.parent if cfg_path.parent.name == "config" else cfg_path.parent

    if args.command == "init":
        return _run_init_wizard(base_dir)

    if args.command == "doctor":
        checks, fails = run_doctor_checks(args.config, env_file=args.env)
        print("\n=== KSC Tee-Time Monitor — Doctor Check ===\n")
        for st, name, detail in checks:
            print(f"  [{st:4s}] {name:18s} {detail}")
        print("")
        if fails:
            print(f"Result: {fails} issue(s) need attention before running 24/7.")
            return 1
        print("Result: All checks passed! Ready to run `ksc-monitor scan-once`.")
        return 0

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
        print(f"Courses / Spots:  {', '.join(cfg.booking.target_courses)} / {cfg.booking.players}+")
        print(f"Time Window:      {cfg.booking.earliest_time}-{cfg.booking.latest_time} (Priority: {', '.join(cfg.booking.preferred_times)})")
        print(f"Exclude Dates:    {[d.isoformat() for d in cfg.booking.exclude_dates] or 'None'}")
        print(f"Skipped Dates:    {[r['play_date'] for r in store.list_ignored_dates(profile_id='owner')] or 'None'}")
        print(f"Ignored Slots:    {[r['slot_key'] for r in store.list_ignored_slots(profile_id='owner')] or 'None'}")
        print(f"Alert Once Mode:  {cfg.schedule.alert_once_while_open} (ntfy buttons={cfg.notifications.ntfy_actions_enabled})")
        if cfg.subscribers:
            print("\nFriend Subscribers:")
            for s in cfg.subscribers:
                state = "ENABLED" if s.enabled else "DISABLED"
                wday_s, wday_e = s.time_window_for_date(date(2026, 12, 21))
                wknd_s, wknd_e = s.time_window_for_date(date(2026, 12, 26))
                print(
                    f"  - {s.id} ({s.name}) [{state}] | Courses={','.join(s.target_courses)} | "
                    f"Spots={s.players}+ | Wkday={wday_s}-{wday_e}, Wknd={wknd_s}-{wknd_e} | "
                    f"Topic={'set' if s.ntfy_topic else 'MISSING'}"
                )
        print(f"Operating Hours:  {cfg.schedule.operating_hours_start}-{cfg.schedule.operating_hours_end} HKT")
        print(f"Blackouts:        {cfg.schedule.blackout_windows or 'None'}")
        print(f"Candidate Dates:  {[d.isoformat() + ' (' + d.strftime('%a') + ')' for d in candidates] or 'None'}")
        print("\nRecent Alerts:")
        for a in store.list_alerts(limit=5):
            print(f"  - {a['timestamp_hkt']} | {a['play_date']} {a['tee_time']} {a['course']} | {a['message']}")
        return 0

    if args.command == "unignore":
        removed = 0
        if args.all:
            removed += store.clear_all_ignores(profile_id="owner")
        if args.date:
            removed += store.unignore_date(args.date)
        if args.slot:
            removed += store.unignore_slot(args.slot)
        if not (args.all or args.date or args.slot):
            print("Specify --all, --date YYYY-MM-DD, or --slot YYYY-MM-DD|Course|HH:MM")
            return 1
        print(f"Removed {removed} ignored rule(s).")
        return 0

    if args.command == "subscriber":
        if args.action == "list":
            if not cfg.subscribers:
                print("No friend subscribers configured.")
                return 0
            for s in cfg.subscribers:
                state = "ENABLED" if s.enabled else "DISABLED"
                wday_s, wday_e = s.time_window_for_date(date(2026, 12, 21))
                wknd_s, wknd_e = s.time_window_for_date(date(2026, 12, 26))
                ig_s = len(store.list_ignored_slots(profile_id=s.id))
                ig_d = len(store.list_ignored_dates(profile_id=s.id))
                print(
                    f"- {s.id} ({s.name}) [{state}] | Courses={','.join(s.target_courses)} | "
                    f"Wkday={wday_s}-{wday_e}, Wknd={wknd_s}-{wknd_e} | "
                    f"Topic={s.ntfy_topic or 'MISSING'} | Ignores={ig_s} slots, {ig_d} dates"
                )
            return 0

        if not args.sub_id:
            print(f"Specify a subscriber id: ksc-monitor subscriber {args.action} <id>")
            return 1
        target_id = args.sub_id.strip().lower()

        if args.action == "test":
            match = next((s for s in cfg.subscribers if s.id == target_id), None)
            if not match:
                print(f"Subscriber {target_id!r} not found.")
                return 1
            if not match.ntfy_topic:
                print(f"Subscriber {target_id!r} has no ntfy topic configured in .env.")
                return 1
            sample = AlertPayload(
                status="spot_open",
                play_date=datetime.now(HKT).date(),
                course=match.target_courses[0],
                tee_time="07:48",
                players=match.players,
                message=f"Test alert for {match.name} — your private tee-time alerts are ready! (Safe to tap buttons.)",
                ntfy_actions=notifier.build_test_ntfy_actions(
                    cmd_topic_override=match.effective_ntfy_cmd_topic,
                    actions_enabled_override=match.ntfy_actions_enabled,
                ),
            )
            ok = notifier.send_ntfy_only(
                f"Test Alert ({match.name})",
                sample,
                topic=match.ntfy_topic,
                actions_enabled=match.ntfy_actions_enabled,
            )
            print("Delivered test alert via ntfy." if ok else "Failed to deliver test alert.")
            return 0 if ok else 1

        cfg_file = cfg.config_path or Path(args.config).resolve()
        with cfg_file.open("r", encoding="utf-8") as fh:
            raw_cfg = yaml.safe_load(fh) or {}
        subs_raw = raw_cfg.get("subscribers") or []
        found = None
        for entry in subs_raw:
            if isinstance(entry, dict) and str(entry.get("id") or "").strip().lower() == target_id:
                found = entry
                break
        if found is None:
            print(f"Subscriber {target_id!r} not found in {cfg_file}.")
            return 1

        if args.action in {"disable", "enable"}:
            found["enabled"] = (args.action == "enable")
            with cfg_file.open("w", encoding="utf-8") as fh:
                yaml.safe_dump(raw_cfg, fh, sort_keys=False)
            print(f"Subscriber {target_id!r} set to enabled={found['enabled']} (auto-reloads on next scan).")
            return 0

        if args.action == "remove":
            env_keys_to_drop = {
                str(found.get("ntfy_topic_env") or "").strip(),
                str(found.get("ntfy_cmd_topic_env") or "").strip(),
            } - {""}
            raw_cfg["subscribers"] = [
                e for e in subs_raw
                if not (isinstance(e, dict) and str(e.get("id") or "").strip().lower() == target_id)
            ]
            with cfg_file.open("w", encoding="utf-8") as fh:
                yaml.safe_dump(raw_cfg, fh, sort_keys=False)
            if env_keys_to_drop and cfg.env_path and cfg.env_path.exists():
                kept_lines = [
                    ln for ln in cfg.env_path.read_text(encoding="utf-8").splitlines()
                    if ln.split("=", 1)[0].strip() not in env_keys_to_drop
                ]
                cfg.env_path.write_text("\n".join(kept_lines) + "\n", encoding="utf-8")
                cfg.env_path.chmod(0o600)
            purged = store.purge_subscriber(target_id)
            print(
                f"Completely erased subscriber {target_id!r} from config.yaml, .env, and SQLite "
                f"({purged} state row(s) removed). Auto-reloads on next scan."
            )
            return 0

    if args.command == "test-notify":
        sample = AlertPayload(
            status="test",
            play_date=datetime.now(HKT).date(),
            course=cfg.booking.course,
            tee_time=cfg.booking.primary_preferred_time,
            players=cfg.booking.players,
            message="Test notification with interactive buttons (safe to tap!).",
            ntfy_actions=notifier.build_test_ntfy_actions(),
        )
        channels = notifier.send("Test Notification (Buttons Ready)", sample)
        print(f"Delivered via: {channels or ['log-only']}")
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
