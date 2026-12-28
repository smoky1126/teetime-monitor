#!/usr/bin/env bash
set -euo pipefail

# Generates and enables a user-level systemd service (no sudo required)
# using your current directory, $HOME, and python3 automatically.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
PYTHON_BIN="$(command -v python3)"
ANDROID_HOME="${ANDROID_HOME:-$HOME/Android/Sdk}"
ANDROID_AVD_HOME="${ANDROID_AVD_HOME:-$HOME/.android/avd}"

SERVICE_DIR="${HOME}/.config/systemd/user"
SERVICE_FILE="${SERVICE_DIR}/ksc-monitor.service"
mkdir -p "${SERVICE_DIR}"

cat > "${SERVICE_FILE}" <<EOF
[Unit]
Description=KSC Public Golf Course 24/7 Tee-Time Availability Monitor
After=network-online.target

[Service]
Type=simple
WorkingDirectory=${PROJECT_DIR}
Environment=ANDROID_HOME=${ANDROID_HOME}
Environment=ANDROID_SDK_ROOT=${ANDROID_HOME}
Environment=ANDROID_AVD_HOME=${ANDROID_AVD_HOME}
Environment=PYTHONPATH=${PROJECT_DIR}/src
ExecStart=${PYTHON_BIN} -m ksc_monitor monitor
LimitNOFILE=65536
Restart=on-failure
RestartSec=30

[Install]
WantedBy=default.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now ksc-monitor.service
systemctl --user status ksc-monitor.service --no-pager
echo ""
echo "View live logs anytime with: journalctl --user -u ksc-monitor.service -f"
