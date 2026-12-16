#!/usr/bin/env bash
set -euo pipefail

# Installs Android SDK cmdline-tools, platform-tools (adb), KVM emulator,
# and creates an Android 14 x86_64 Google Play AVD ("ksc_avd").
# Works on x86_64 Linux with /dev/kvm (no sudo required).

export ANDROID_HOME="${ANDROID_HOME:-$HOME/Android/Sdk}"
export ANDROID_SDK_ROOT="${ANDROID_HOME}"
export ANDROID_AVD_HOME="${ANDROID_AVD_HOME:-$HOME/.android/avd}"
AVD_NAME="${AVD_NAME:-ksc_avd}"
SYS_IMAGE="${SYS_IMAGE:-system-images;android-34;google_apis_playstore;x86_64}"

echo "=== [1/4] Checking KVM & Java ==="
if [[ ! -r /dev/kvm || ! -w /dev/kvm ]]; then
  echo "ERROR: /dev/kvm is not readable/writable by $(whoami)." >&2
  echo "Fix:   sudo usermod -aG kvm $(whoami)  (then log out and back in)" >&2
  exit 1
fi
java -version

echo "=== [2/4] Installing Android SDK cmdline-tools to ${ANDROID_HOME} ==="
mkdir -p "${ANDROID_HOME}/cmdline-tools" "${ANDROID_AVD_HOME}"
if [[ ! -x "${ANDROID_HOME}/cmdline-tools/latest/bin/sdkmanager" ]]; then
  TMP_ZIP="/tmp/android-cmdline-tools.zip"
  CMDLINE_URL="$(curl -fsSL https://developer.android.com/studio 2>/dev/null \
    | grep -Eo 'https://dl\.google\.com/android/repository/commandlinetools-linux-[0-9]+_latest\.zip' \
    | head -n 1 || true)"
  if [[ -z "${CMDLINE_URL}" ]]; then
    CMDLINE_URL="https://dl.google.com/android/repository/commandlinetools-linux-11076708_latest.zip"
  fi
  echo "Downloading ${CMDLINE_URL}..."
  curl -fL --retry 3 -o "${TMP_ZIP}" "${CMDLINE_URL}"
  rm -rf "${ANDROID_HOME}/cmdline-tools/latest" "${ANDROID_HOME}/cmdline-tools/cmdline-tools"
  unzip -q "${TMP_ZIP}" -d "${ANDROID_HOME}/cmdline-tools"
  mv "${ANDROID_HOME}/cmdline-tools/cmdline-tools" "${ANDROID_HOME}/cmdline-tools/latest"
  rm -f "${TMP_ZIP}"
else
  echo "sdkmanager already installed."
fi

export PATH="${ANDROID_HOME}/cmdline-tools/latest/bin:${ANDROID_HOME}/platform-tools:${ANDROID_HOME}/emulator:${PATH}"

echo "=== [3/4] Installing platform-tools, emulator, and Android 14 Google Play image ==="
yes | sdkmanager --sdk_root="${ANDROID_HOME}" --licenses >/dev/null || true
sdkmanager --sdk_root="${ANDROID_HOME}" \
  "platform-tools" \
  "emulator" \
  "platforms;android-34" \
  "${SYS_IMAGE}"

echo "=== [4/4] Creating AVD '${AVD_NAME}' ==="
if ! avdmanager list avd -c | grep -qx "${AVD_NAME}"; then
  echo "no" | avdmanager create avd \
    --name "${AVD_NAME}" \
    --package "${SYS_IMAGE}" \
    --device "pixel_6" \
    --force
  AVD_INI="${ANDROID_AVD_HOME}/${AVD_NAME}.avd/config.ini"
  if [[ -f "${AVD_INI}" ]]; then
    sed -i 's/^hw.ramSize=.*/hw.ramSize=4096/' "${AVD_INI}" || true
    grep -q '^hw.ramSize=' "${AVD_INI}" || echo "hw.ramSize=4096" >> "${AVD_INI}"
    grep -q '^hw.cpu.ncore=' "${AVD_INI}" || echo "hw.cpu.ncore=4" >> "${AVD_INI}"
    grep -q '^hw.keyboard=' "${AVD_INI}" || echo "hw.keyboard=yes" >> "${AVD_INI}"
    grep -q '^disk.dataPartition.size=' "${AVD_INI}" || echo "disk.dataPartition.size=6144M" >> "${AVD_INI}"
  fi
else
  echo "AVD '${AVD_NAME}' already exists."
fi

echo ""
echo "=== Android Emulator Setup Complete ==="
echo "ANDROID_HOME: ${ANDROID_HOME}"
echo "ADB:          $(adb version | head -n 1)"
echo "AVDs:         $(emulator -list-avds | tr '\n' ' ')"
