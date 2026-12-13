#!/usr/bin/env bash
# Removes ClipSend: background service, shortcuts, app menu entry and files.
# Keeps your pairing key (~/.config/clipsend) unless you pass --all.
set -uo pipefail

APP_DIR="$HOME/.local/share/clipsend"

systemctl --user disable --now clipsend.service 2>/dev/null
rm -f "$HOME/.config/systemd/user/clipsend.service"
systemctl --user daemon-reload 2>/dev/null

if command -v gsettings >/dev/null; then
  python3 - <<'PY'
import ast, subprocess
SCHEMA = "org.gnome.settings-daemon.plugins.media-keys"
BASE = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/"
out = subprocess.run(["gsettings", "get", SCHEMA, "custom-keybindings"], capture_output=True, text=True).stdout.strip()
paths = ast.literal_eval(out.replace("@as ", "")) if out else []
ours = {BASE + "clipsend-selection/", BASE + "clipsend-clipboard/"}
subprocess.run(["gsettings", "set", SCHEMA, "custom-keybindings", str([p for p in paths if p not in ours])])
for p in ours:
    subprocess.run(["gsettings", "reset-recursively", f"{SCHEMA}.custom-keybinding:{p}"])
PY
fi

rm -f "$HOME/.local/bin/clipsend" "$HOME/.local/share/applications/clipsend.desktop"
rm -rf "$APP_DIR"
if [ "${1:-}" = "--all" ]; then
  rm -rf "$HOME/.config/clipsend"
  echo "Removed ClipSend and its pairing key. You'll need to pair again after reinstalling."
else
  echo "Removed ClipSend. Your pairing key is kept, so reinstalling won't need a new QR scan."
fi
