# KSC Tee-Time Availability Monitor ⛳

A lightweight, **read-only** availability monitor for **The Jockey Club Kau Sai Chau Public Golf Course (KSC)** in Hong Kong.

Instead of manually refreshing the JCKSC app all day hoping for a cancellation, this tool periodically checks the native **Reservation Status** screen on an Android emulator (or a spare USB Android phone) and sends you an **instant push notification** via **`ntfy`** (free iPhone/Android app), **Gmail** (with live screenshot attached), or **WhatsApp** the moment a spot opens in your preferred course and tee-time window—so you can open the official JCKSC app on your phone and book it yourself.

---

## Features

- **Read-Only Availability Monitoring:** Checks the official JCKSC app's native **Reservation Status** screen—no website scraping, no CAPTCHA/RoomQ bypassing, and no automated booking.
- **Instant Push Alerts + Screenshots:**
  - **`ntfy` (Recommended, Free, 20-second setup):** Urgent iPhone/Android banner notifications + live screenshot.
  - **Gmail SMTP (Optional):** Email backup with the live green-cell screenshot attached.
  - **WhatsApp (Optional):** Supports CallMeBot, Twilio WhatsApp, or Meta Cloud API.
- **Phone-Session Safe (`allow_session_takeover: false`):**
  - KSC only allows 1 device logged in at a time.
  - Whenever your phone is logged in, the monitor sees KSC's *"You have logged in with another device... [CANCEL] [OK]"* dialog, **always taps `CANCEL`** (never kicks you off your phone or drops your morning queue!), and re-checks every 5 minutes until you log out.
  - Built-in **`09:20–10:30 HKT`** morning lineup blackout window so it never interrupts your 9:30 AM rush.
- **Flexible Rules:** Filter by course (`South` / `North` / `East`), tee-time window (e.g. `07:30–07:48` on KSC's 9-minute intervals), minimum open spots (`1`–`4`), days of the week (`Mon–Sun`), and specific `exclude_dates`.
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

### Step 1: Clone & Install Python Dependencies
```bash
git clone https://github.com/smoky1126/teetime-monitor.git
cd teetime-monitor
pip3 install --user PyYAML
```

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

### Step 4: Run the 30-Second Setup Wizard
```bash
PYTHONPATH=src python3 -m ksc_monitor init
```
The wizard prompts you for:
- Target course (`South` / `North` / `East`) and tee-time window (e.g., `07:30` to `07:48`)
- Days to monitor (`all` Mon–Sun or `weekdays`)
- Your private **`ntfy` topic name** (auto-generated or custom)
- Optional **Gmail App Password** backup and **JCKSC login** (saved strictly to `.env` with `chmod 600`)

### Step 5: Set Up Instant Push Notifications on Your iPhone / Android (`ntfy`)
1. Install the free **ntfy** app from the [App Store](https://apps.apple.com/app/ntfy/id1625396347) or [Google Play](https://play.google.com/store/apps/details?id=io.heckel.ntfy).
2. Open **ntfy** → tap **`+`** → enter the exact `NTFY_TOPIC` you chose in Step 4 → tap **Subscribe** and allow notifications.
3. *(iPhone tip)* Go to **iPhone Settings → Notifications → ntfy** and enable **Allow Notifications**, **Banners (Persistent)**, **Sounds**, and **Time Sensitive Notifications**, then force-close and reopen the `ntfy` app once so iOS registers your push token.
4. Lock your phone and test delivery:
   ```bash
   PYTHONPATH=src python3 -m ksc_monitor test-notify
   ```

### Step 6: Test One Live Scan & Enable 24/7 Monitoring
Run a single live check right now:
```bash
PYTHONPATH=src python3 -m ksc_monitor scan-once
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
| `booking.course` | `South`, `North`, or `East` | `"South"` |
| `booking.players` | Minimum open spots (`1` alerts on any 1, 2, 3, or 4 open spots) | `1` |
| `booking.earliest_time` / `latest_time` | Alert window (`HH:MM`, 24-hour). South Course uses 9-min intervals (`07:30`, `07:39`, `07:48`...) | `"07:30"` – `"07:48"` |
| `booking.allowed_weekdays` | `0=Mon` .. `6=Sun` | `[0, 1, 2, 3, 4, 5, 6]` |
| `booking.exclude_dates` | List of `"YYYY-MM-DD"` dates you cannot play | `[]` |
| `booking.ignore_existing_bookings` | `true` = keep alerting all week even if you already booked a round; `false` = sync `My Bookings` and skip already-booked weeks | `true` |
| `schedule.operating_hours_start` / `end` | Active HKT hours (sleeps overnight) | `"09:00"` – `"20:00"` |
| `schedule.blackout_windows` | HKT `HH:MM-HH:MM` ranges to skip scanning (e.g. morning 9:30 lineup) | `["09:20-10:30"]` |
| `schedule.allow_session_takeover` | **Keep `false`!** Always taps `CANCEL` if your phone is logged in so it never kicks you out | `false` |

After editing `config/config.yaml`, restart the service:
```bash
systemctl --user restart ksc-monitor.service
```

---

## Useful Commands

```bash
# View configured targets & recent alerts
PYTHONPATH=src python3 -m ksc_monitor status

# Run one live scan immediately (no alerts sent)
PYTHONPATH=src python3 -m ksc_monitor scan-once --no-alerts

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
