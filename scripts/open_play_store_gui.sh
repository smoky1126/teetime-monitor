#!/usr/bin/env bash
set -euo pipefail

# Launches ksc_avd with a visible GUI window on your desktop/VNC/XRDP session
# and opens Google Play Store directly to the official JCKSC Public Golf Course app.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export ANDROID_HOME="${ANDROID_HOME:-$HOME/Android/Sdk}"
export PATH="${ANDROID_HOME}/platform-tools:${PATH}"

if [[ -z "${DISPLAY:-}" ]]; then
  echo "DISPLAY is not set. Run this inside a desktop/VNC/XRDP terminal (e.g. export DISPLAY=:10)." >&2
  exit 1
fi

SHOW_WINDOW=1 EMU_PORT=5560 bash "${SCRIPT_DIR}/start_emulator.sh"
echo "Opening Google Play Store for JCKSC Public Golf Course (hk.org.kscgolf.booking)..."
adb -s emulator-5560 shell am start -a android.intent.action.VIEW -d "market://details?id=hk.org.kscgolf.booking"
echo "Sign into Google Play, tap Install, open JCKSC, and sign in once."
