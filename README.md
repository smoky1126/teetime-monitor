# KSC Tee-Time Availability Monitor ⛳

A lightweight, **read-only** availability monitor for **The Jockey Club Kau Sai Chau Public Golf Course (KSC)** in Hong Kong.

Instead of manually refreshing the JCKSC app all day hoping for a cancellation, this tool periodically checks the native **Reservation Status** screen on an Android emulator (or a spare USB Android phone) and sends you an **instant push notification** via **`ntfy`** (free iPhone/Android app), **Gmail** (with live screenshot attached), or **WhatsApp** the moment a spot opens in your preferred course and tee-time window—so you can open the official JCKSC app on your phone and book it yourself.

---

## Features

- **Read-Only Availability Monitoring:** Checks the official JCKSC app's native **Reservation Status** screen—no website scraping, no CAPTCHA/RoomQ bypassing, and no automated booking.
- **Any Tee Time & Multi-Course Support:** Monitor one or multiple courses (`["South", "North"]` or all 3) and **any tee-time window** (morning, midday, or afternoon—automatically scrolls the grid only when needed).
- **Single Combined Push Alert + One-Tap Phone Buttons:**
  - **`ntfy` (Recommended, Free, 20-second setup):** One crisp lock-screen alert (`OPEN: Thu 17 Dec - South 07:48 (2 spots)`) with the live screenshot embedded inside it and **3 interactive buttons** right on the notification: **`Ignore 07:48`**, **`Skip Thu 17 Dec`**, and **`Taking it (30m)`** (zero firewall/port setup required).
  - **Gmail SMTP (Optional):** Email backup with the live screenshot attached.
  - **WhatsApp (Optional):** Supports CallMeBot, Twilio WhatsApp, or Meta Cloud API.
- **No Repeat Nagging (`alert_once_while_open: true`):**
  - Notifies you **once** when a slot flips from Full → Open, then stays silent while it remains open (only re-alerting if it gets booked and later re-opens as a brand-new cancellation—unless you tapped **Ignore**).
- **Isolated Multi-Friend Profiles (`subscribers:`):**
  - Share your single scanner with non-technical golf friends—each friend gets their own private `ntfy` topic, custom weekday/weekend rules, and completely isolated **Ignore / Skip Day / Pause** buttons (nothing they tap ever affects your alerts). Disable or erase any friend in one command (`ksc-monitor subscriber disable/remove <id>`).
- **Phone-Session Safe (`allow_session_takeover: false`):**
  - KSC only allows 1 device logged in at a time.
  - Whenever your phone is logged in, the monitor sees KSC's *"You have logged in with another device... [CANCEL] [OK]"* dialog, **always taps `CANCEL`** (never kicks you off your phone or drops your morning queue!), and re-checks every 5 minutes until you log out.
  - Built-in **`09:20–10:30 HKT`** morning lineup blackout window so it never interrupts your 9:30 AM rush.
- **Zero-Friction Maintenance:**
  - **Auto-reload `config.yaml`:** Edit `exclude_dates`, courses, or time windows and changes apply automatically on the next scan (no restart needed).
  - **Failure Watchdog:** Alerts you if 3 consecutive scans fail, and sends a *"Monitor Recovered"* notice once healthy again.
  - **Built-in `doctor` Check & Auto-Cleanup:** Run `ksc-monitor doctor` to diagnose setup issues, and old screenshots auto-prune after 14 days.
- **Smart Deduplication:** 30-minute per-slot alert cooldown + 10-minute post-alert pause so you can book undisturbed without notification spam.

---

## How It Works

```text
  [ksc-monitor daemon (09:00–20:00 HKT)]
          │
          ▼  (every 2–3 min, outside blackout windows)
  [Android KVM Emulator or USB Phone]
          │  Opens official JCKSC App → Golf Booking → Reservation Status
          │  Reads live South / North / East tee-time grid (green = open)
          ▼
  [Open spot in your target window?]
          ├── No  → Shuts down emulator cleanly & sleeps 2–3 min
          └── Yes → Captures screenshot → Sends instant ntfy / Gmail / WhatsApp alert!
                    (You open JCKSC on your phone and book it manually.)
```

---

## Quick Start (5 Minutes on Ubuntu / Debian Linux with KVM)

### Prerequisites
- Linux `x86_64` with KVM enabled (`/dev/kvm`) — or any Mac/Windows machine using Android Studio / a spare USB Android phone (see [Mac / Windows / USB Phone Guide](#running-on-macos-windows-or-a-spare-usb-android-phone) below).
- Python 3.8+, Java 17 (`openjdk-17-jdk`), `curl`, `unzip`.

```bash
sudo apt-get update
sudo apt-get install -y python3 python3-pip openjdk-17-jdk curl unzip
```

### Step 1: Clone & Install CLI (`ksc-monitor`)
```bash
git clone https://github.com/smoky1126/teetime-monitor.git
cd teetime-monitor
pip3 install --user -e .
```
*(Make sure `~/.local/bin` is on your `PATH`, or run `PYTHONPATH=src python3 -m ksc_monitor ...` directly.)*

### Step 2: Set Up the Android Emulator (`ksc_avd`)
```bash
chmod +x scripts/*.sh
bash scripts/setup_android_env.sh
```
This installs the Android SDK (`~/Android/Sdk`), `adb`, and creates an Android 14 Google Play AVD named `ksc_avd` on dedicated port **`emulator-5560`**.

### Step 3: Install & Sign Into the Official JCKSC App Once
Open a terminal inside your Linux desktop / VNC / Remote Desktop session and run:
```bash
bash scripts/open_play_store_gui.sh
```
1. Sign into **Google Play** inside the emulator window.
2. Tap **Install** on **JCKSC Public Golf Course** (`hk.org.kscgolf.booking`).
3. Open the JCKSC app and sign in once with your KSC account.
4. Close the emulator cleanly:
   ```bash
   bash scripts/stop_emulator.sh
   ```

### Step 4: Run the 30-Second Setup Wizard & Doctor Check
```bash
ksc-monitor init
ksc-monitor doctor
```
The wizard prompts you for:
- Target course(s) (`South`, `South, North`, or `All`), minimum open spots (`1`–`4`), and any tee-time window (morning or afternoon)
- Days to monitor (`all`, `weekdays`, or `weekends`)
- Your private **`ntfy` topic name** (auto-generated or custom)
- Optional **Gmail App Password** backup and **JCKSC login** (saved strictly to `.env` with `chmod 600`)

### Step 5: Set Up Instant Push Notifications on Your iPhone / Android (`ntfy`)
1. Install the free **ntfy** app from the [App Store](https://apps.apple.com/app/ntfy/id1625396347) or [Google Play](https://play.google.com/store/apps/details?id=io.heckel.ntfy).
2. Open **ntfy** → tap **`+`** → enter the exact `NTFY_TOPIC` you chose in Step 4 → tap **Subscribe** and allow notifications.
3. *(iPhone tip)* Go to **iPhone Settings → Notifications → ntfy** and enable **Allow Notifications**, **Banners (Persistent)**, **Sounds**, and **Time Sensitive Notifications**, then force-close and reopen the `ntfy` app once so iOS registers your push token.
4. Lock your phone and test delivery:
   ```bash
   ksc-monitor test-notify
   ```

### Step 6: Test One Live Scan & Enable 24/7 Monitoring
Run a single live check right now:
```bash
ksc-monitor scan-once
```
Once that prints your upcoming dates cleanly, install and start the 24/7 background service (auto-starts on reboot, no `sudo` needed):
```bash
bash scripts/install_service.sh
```

---

## Running on macOS, Windows, or a Spare USB Android Phone

You do **not** need a Linux KVM server if you have a spare Android phone or run Android Studio on Mac/Windows:

1. **Using a spare Android phone (USB):**
   - Enable **Developer Options → USB Debugging** on the Android phone and plug it into your computer.
   - Install the official **JCKSC Public Golf Course** app on the phone and sign in.
   - Run `adb devices` to get your phone's serial (e.g. `RF8M123456`).
   - In `config/config.yaml`, set:
     ```yaml
     driver:
       android_device_name: "RF8M123456"
       on_demand_emulator: false
     ```
2. **Using Android Studio Emulator on macOS / Windows:**
   - Create & launch an Android 14 Google Play AVD in Android Studio, install JCKSC, and note its serial from `adb devices` (usually `emulator-5554`).
   - In `config/config.yaml`, set `android_device_name: "emulator-5554"` and `on_demand_emulator: false`.
3. Run the monitor:
   ```bash
   PYTHONPATH=src python3 -m ksc_monitor monitor
   ```

---

## Configuration Guide (`config/config.yaml`)

| Key | Description | Default |
|---|---|---|
| `booking.courses` | List of courses to scan: `["South"]`, `["South", "North"]`, etc. | `["South"]` |
| `booking.players` | Minimum open spots (`1` alerts on any 1, 2, 3, or 4 open spots) | `1` |
| `booking.earliest_time` / `latest_time` | Alert window (`HH:MM`, 24-hour). Auto-scrolls grid for midday/afternoon windows | `"07:30"` – `"07:48"` |
| `booking.allowed_weekdays` | `0=Mon` .. `6=Sun` | `[0, 1, 2, 3, 4, 5, 6]` |
| `booking.exclude_dates` | List of `"YYYY-MM-DD"` dates you cannot play | `[]` |
| `booking.ignore_existing_bookings` | `true` = keep alerting all week even if you already booked a round; `false` = sync `My Bookings` and skip already-booked weeks | `true` |
| `schedule.operating_hours_start` / `end` | Active HKT hours (sleeps overnight) | `"09:00"` – `"20:00"` |
| `schedule.blackout_windows` | HKT `HH:MM-HH:MM` ranges to skip scanning (e.g. morning 9:30 lineup) | `["09:20-10:30"]` |
| `schedule.allow_session_takeover` | **Keep `false`!** Always taps `CANCEL` if your phone is logged in so it never kicks you out | `false` |
| `schedule.alert_once_while_open` | Notify **once** when a slot opens; stay quiet while it stays open | `true` |
| `schedule.failure_alert_threshold` | Watchdog push alert after N consecutive scan failures (`0` to disable) | `3` |
| `schedule.artifact_retention_days` | Auto-delete old screenshots/debug files after N days | `14` |
| `notifications.ntfy_actions_enabled` | Attach one-tap `Ignore` / `Skip Day` / `Taking it (30m)` buttons on `ntfy` alerts | `true` |

Changes saved to `config/config.yaml` are **auto-reloaded on the next scan**—no restart required!

---

## Useful Commands

```bash
# Diagnose Python, KVM, ADB, AVD, .env, and alert setup
ksc-monitor doctor

# View configured targets, ignored rules & recent alerts
ksc-monitor status

# Undo an ignored slot or skipped date tapped from your phone
ksc-monitor unignore --all
ksc-monitor unignore --date 2026-12-22

# Manage optional friend subscriber profiles (zero setup for friends!)
ksc-monitor subscriber list
ksc-monitor subscriber test friend1
ksc-monitor subscriber disable friend1
ksc-monitor subscriber remove friend1

# Run one live scan immediately (no alerts sent)
ksc-monitor scan-once --no-alerts

# Watch live background logs (Linux systemd)
journalctl --user -u ksc-monitor.service -f

# Stop / restart background service
systemctl --user stop ksc-monitor.service
systemctl --user restart ksc-monitor.service
```

---

## Troubleshooting

- **`ntfy` messages show inside the app on iPhone, but no pop-up banner:**
  1. Ensure **Settings → Notifications → ntfy** has **Allow Notifications**, **Banners**, **Sounds**, and **Time Sensitive** turned ON.
  2. Force-close and reopen the `ntfy` app once to register the iOS push token.
  3. Lock your iPhone before running `test-notify` (iOS hides banners while `ntfy` itself is open in the foreground).
- **Monitor says `Phone session is active -> backing off 5 min`:**
  - That's the safety guard working! Because KSC allows only 1 logged-in device at a time, `ksc-monitor` will never kick your phone out. Simply tap **Log Out** on your phone when you're done, and the monitor will log back in automatically within 5 minutes.
  - If you want to explicitly hand the session back without logging out on your phone, run:
    ```bash
    PYTHONPATH=src python3 -m ksc_monitor scan-once --takeover --no-alerts
    ```
- **Gmail alerts fail with `535 Username and Password not accepted`:**
  - Make sure `GMAIL_FROM` matches the exact Google account that generated the 16-letter **Google App Password** (regular Gmail passwords are rejected by Google SMTP).

---

## Disclaimer

This project is an **independent, personal, read-only availability notification tool** and is not affiliated with The Jockey Club Kau Sai Chau Public Golf Course. It does **not** bypass security verification gates, CAPTCHAs, or virtual waiting rooms, and it does **not** perform automated bookings. Please use polite polling intervals and respect KSC's Terms and Conditions.
