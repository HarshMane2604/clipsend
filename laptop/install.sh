#!/usr/bin/env bash
# ClipSend installer for Ubuntu (GNOME). Run from the laptop/ folder:  ./install.sh
# Installs into your home folder, starts in the background at every login,
# and sets up the Ctrl+Alt+C / Ctrl+Alt+X shortcuts.
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="$HOME/.local/share/clipsend"
BIN="$HOME/.local/bin/clipsend"
UNIT_DIR="$HOME/.config/systemd/user"
DESKTOP="$HOME/.local/share/applications/clipsend.desktop"

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }

# 1. System tools: clipboard readers, notifications, Python venv --------------
say "1/6  Checking system tools"
missing=()
command -v wl-paste    >/dev/null || missing+=(wl-clipboard)
command -v xclip       >/dev/null || missing+=(xclip)
command -v notify-send >/dev/null || missing+=(libnotify-bin)
python3 -c "import ensurepip" 2>/dev/null || missing+=(python3-venv)
if ((${#missing[@]})); then
  echo "Installing: ${missing[*]} (needs your password once)"
  sudo apt-get install -y "${missing[@]}"
else
  echo "All present."
fi

# 2. App files and its own Python environment --------------------------------
say "2/6  Installing ClipSend into $APP_DIR"
mkdir -p "$APP_DIR" "$(dirname "$BIN")"
[ -d "$APP_DIR/venv" ] || python3 -m venv "$APP_DIR/venv"
"$APP_DIR/venv/bin/pip" install --quiet --upgrade pip websockets qrcode cryptography
install -m 644 "$SRC/clipsend.py" "$APP_DIR/clipsend.py"
cat > "$BIN" <<EOF
#!/bin/sh
exec "$APP_DIR/venv/bin/python" "$APP_DIR/clipsend.py" "\$@"
EOF
chmod +x "$BIN"

# 3. Background service: starts at login, restarts if it crashes --------------
say "3/6  Setting up the background service"
mkdir -p "$UNIT_DIR"
cat > "$UNIT_DIR/clipsend.service" <<EOF
[Unit]
Description=ClipSend: send selected text from this laptop to your phone

[Service]
ExecStart=$APP_DIR/venv/bin/python $APP_DIR/clipsend.py serve
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
systemctl --user enable --now clipsend.service >/dev/null
systemctl --user restart clipsend.service

# 4. Keyboard shortcuts (replaces any old ClipSend ones you added by hand) ----
say "4/6  Adding shortcuts Ctrl+Alt+C and Ctrl+Alt+X"
if command -v gsettings >/dev/null; then
  "$APP_DIR/venv/bin/python" - "$BIN" <<'PY'
import ast, subprocess, sys
BIN = sys.argv[1]
SCHEMA = "org.gnome.settings-daemon.plugins.media-keys"
BASE = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/"
def get(schema, key):
    out = subprocess.run(["gsettings", "get", schema, key], capture_output=True, text=True).stdout.strip()
    return ast.literal_eval(out.replace("@as ", "")) if out else []
def get_one(path, key):
    out = subprocess.run(["gsettings", "get", f"{SCHEMA}.custom-keybinding:{path}", key],
                         capture_output=True, text=True).stdout.strip()
    return ast.literal_eval(out) if out else ""
def set_one(path, key, value):
    subprocess.run(["gsettings", "set", f"{SCHEMA}.custom-keybinding:{path}", key, value], check=True)

paths = get(SCHEMA, "custom-keybindings")
ours = {BASE + "clipsend-selection/": ("ClipSend: send selected text", f"{BIN} send", "<Primary><Alt>c"),
        BASE + "clipsend-clipboard/": ("ClipSend: send copied text", f"{BIN} send --clipboard", "<Primary><Alt>x")}
# Drop shortcuts made by hand earlier that ran clipsend, so the keys aren't bound twice.
kept = []
for p in paths:
    if p in ours:
        continue
    if "clipsend" in get_one(p, "command"):
        print(f"  removed old hand-made shortcut: {get_one(p, 'name') or p}")
        continue
    kept.append(p)
for p, (name, cmd, keys) in ours.items():
    set_one(p, "name", name)
    set_one(p, "command", cmd)
    set_one(p, "binding", keys)
subprocess.run(["gsettings", "set", SCHEMA, "custom-keybindings", str(kept + list(ours))], check=True)
print("  done")
PY
else
  echo "gsettings not found: add the shortcuts in Settings > Keyboard (see README)."
fi

# 5. App menu entry: opens the pairing QR -------------------------------------
say "5/6  Adding ClipSend to the app menu"
mkdir -p "$(dirname "$DESKTOP")"
cat > "$DESKTOP" <<EOF
[Desktop Entry]
Type=Application
Name=ClipSend
Comment=Pair your phone to receive text from this laptop
Exec=$BIN pair
Icon=edit-paste
Terminal=false
Categories=Utility;
EOF

# 6. Done: show the pairing page ----------------------------------------------
say "6/6  Done"
sleep 1
if systemctl --user is-active --quiet clipsend.service; then
  echo "ClipSend is running in the background and will start at every login."
else
  echo "The service didn't start. Check:  journalctl --user -u clipsend -n 30"
fi
echo "Opening the pairing page. Scan it with the ClipSend app (skip if already paired)."
"$BIN" pair || true
echo
echo "Uninstall any time with:  $SRC/uninstall.sh"
