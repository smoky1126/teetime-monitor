#!/usr/bin/env bash
set -euo pipefail

# Cleanly shuts down ONLY emulator-5560 (or custom EMU_PORT).

export ANDROID_HOME="${ANDROID_HOME:-$HOME/Android/Sdk}"
export PATH="${ANDROID_HOME}/platform-tools:${PATH}"

EMU_PORT="${EMU_PORT:-5560}"
TARGET_SERIAL="emulator-${EMU_PORT}"

if adb devices | grep -q "^${TARGET_SERIAL}[[:space:]]"; then
  echo "Shutting down ${TARGET_SERIAL}..."
  adb -s "${TARGET_SERIAL}" emu kill || true
  for _ in $(seq 1 20); do
    if ! adb devices | grep -q "^${TARGET_SERIAL}[[:space:]]"; then
      echo "${TARGET_SERIAL} stopped cleanly."
      exit 0
    fi
    sleep 1
  done
else
  echo "${TARGET_SERIAL} is not running."
fi
