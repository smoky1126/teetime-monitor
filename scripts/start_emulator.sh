#!/usr/bin/env bash
set -euo pipefail

# Starts ksc_avd on dedicated port 5560 in Asia/Hong_Kong timezone.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

export ANDROID_HOME="${ANDROID_HOME:-$HOME/Android/Sdk}"
export ANDROID_SDK_ROOT="${ANDROID_HOME}"
export ANDROID_AVD_HOME="${ANDROID_AVD_HOME:-$HOME/.android/avd}"
export PATH="${ANDROID_HOME}/platform-tools:${ANDROID_HOME}/emulator:${PATH}"

AVD_NAME="${AVD_NAME:-ksc_avd}"
EMU_PORT="${EMU_PORT:-5560}"
TARGET_SERIAL="emulator-${EMU_PORT}"
LOG_DIR="${PROJECT_DIR}/data/logs"
mkdir -p "${LOG_DIR}"

# Raise open-file limit so Android Emulator + KVM + SwiftShader never hit EMFILE (-24)
ulimit -n 65536 2>/dev/null || ulimit -n 16384 2>/dev/null || true

HEADLESS_FLAGS="-no-window -gpu swiftshader_indirect"
if [[ "${SHOW_WINDOW:-0}" == "1" ]]; then
  HEADLESS_FLAGS="-gpu auto"
fi

adb start-server >/dev/null

EMU_PID=""
if ! adb devices | grep -q "^${TARGET_SERIAL}[[:space:]]"; then
  if ! pgrep -f "avd ${AVD_NAME}" >/dev/null 2>&1; then
    rm -f "${ANDROID_AVD_HOME}/${AVD_NAME}.avd/"*.lock 2>/dev/null || true
  fi
  echo "Starting Android emulator '${AVD_NAME}' on ${TARGET_SERIAL}..."
  # shellcheck disable=SC2086
  nohup emulator -avd "${AVD_NAME}" \
    ${HEADLESS_FLAGS} \
    -no-audio \
    -no-boot-anim \
    -no-metrics \
    -timezone Asia/Hong_Kong \
    -memory 4096 \
    -cores 4 \
    -port "${EMU_PORT}" \
    >"${LOG_DIR}/emulator.log" 2>&1 &
  EMU_PID=$!
  echo "Emulator PID: ${EMU_PID}"
else
  echo "Emulator already running on ${TARGET_SERIAL}."
fi

echo "Waiting for ${TARGET_SERIAL} to finish booting..."
BOOTED=0
for _ in $(seq 1 60); do
  if [[ -n "${EMU_PID}" ]] && ! kill -0 "${EMU_PID}" 2>/dev/null; then
    echo "ERROR: Emulator PID ${EMU_PID} exited unexpectedly during boot!" >&2
    tail -n 25 "${LOG_DIR}/emulator.log" >&2 || true
    exit 1
  fi
  STATE="$(adb -s "${TARGET_SERIAL}" get-state 2>/dev/null | tr -d '\r' || true)"
  if [[ "${STATE}" == "device" ]]; then
    BOOT="$(adb -s "${TARGET_SERIAL}" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r' || true)"
    if [[ "${BOOT}" == "1" ]]; then
      echo "Android boot completed on ${TARGET_SERIAL}."
      BOOTED=1
      break
    fi
  fi
  sleep 2
done

if [[ "${BOOTED}" != "1" ]]; then
  echo "ERROR: Timed out waiting for ${TARGET_SERIAL} to boot." >&2
  if [[ -n "${EMU_PID}" ]]; then
    kill -9 "${EMU_PID}" 2>/dev/null || true
  fi
  tail -n 25 "${LOG_DIR}/emulator.log" >&2 || true
  exit 1
fi

adb -s "${TARGET_SERIAL}" shell settings put global stay_on_while_plugged_in 3 || true
adb -s "${TARGET_SERIAL}" shell settings put global window_animation_scale 0 || true
adb -s "${TARGET_SERIAL}" shell settings put global transition_animation_scale 0 || true
adb -s "${TARGET_SERIAL}" shell settings put global animator_duration_scale 0 || true
echo "TARGET_SERIAL=${TARGET_SERIAL}"
adb devices
