#!/usr/bin/env bash
set -euo pipefail

# Install and start the always-on macOS LaunchAgent for WhatsApp to Second Brain.
# Uses the current repo directory and your active python3 dynamically (no hardcoded usernames).

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
PYTHON_BIN="$(command -v python3)"
PLIST_LABEL="com.whatsapp.secondbrain"
PLIST_PATH="${HOME}/Library/LaunchAgents/${PLIST_LABEL}.plist"
OUT_LOG="${HOME}/Library/Logs/whatsapp-second-brain.out.log"
ERR_LOG="${HOME}/Library/Logs/whatsapp-second-brain.err.log"

if [ ! -f "${PROJECT_DIR}/.env" ]; then
  echo "Error: ${PROJECT_DIR}/.env not found."
  echo "Run: cp .env.example .env  and add your LLM_API_KEY first."
  exit 1
fi

echo "Project directory : ${PROJECT_DIR}"
echo "Python binary     : ${PYTHON_BIN}"
echo "LaunchAgent plist : ${PLIST_PATH}"

mkdir -p "${HOME}/Library/LaunchAgents" "${HOME}/Library/Logs"

cat > "${PLIST_PATH}" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>${PLIST_LABEL}</string>

    <key>ProgramArguments</key>
    <array>
        <string>${PYTHON_BIN}</string>
        <string>${PROJECT_DIR}/service.py</string>
    </array>

    <key>WorkingDirectory</key>
    <string>${PROJECT_DIR}</string>

    <key>EnvironmentVariables</key>
    <dict>
        <key>PYTHONUNBUFFERED</key>
        <string>1</string>
    </dict>

    <key>RunAtLoad</key>
    <true/>

    <key>KeepAlive</key>
    <true/>

    <key>ThrottleInterval</key>
    <integer>10</integer>

    <key>StandardOutPath</key>
    <string>${OUT_LOG}</string>

    <key>StandardErrorPath</key>
    <string>${ERR_LOG}</string>
</dict>
</plist>
EOF

plutil -lint "${PLIST_PATH}"
launchctl bootout "gui/$(id -u)" "${PLIST_PATH}" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "${PLIST_PATH}"

echo ""
echo "Background service started!"
echo "Logs: tail -f \"${OUT_LOG}\" \"${ERR_LOG}\""
echo "To pair WhatsApp via QR code, run: python3 -m streamlit run app.py --server.port 8510"
