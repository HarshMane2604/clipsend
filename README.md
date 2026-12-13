# ClipSend

Copy on Linux, paste on Android. A tiny clipboard bridge I built because I was tired of WhatsApp-ing links to myself.

Select text on the laptop, press a shortcut, and it lands on your phone's clipboard. No account, no cloud: it only works on your own Wi-Fi.

## How it works

```
Laptop (Python)                         Phone (Android app)
select text -> Ctrl+Alt+C -> server  ==WebSocket over Wi-Fi==>  clipboard + toast
```

- `laptop/clipsend.py`: runs a small WebSocket server and shows a QR code to pair the phone.
- `android/`: the phone app. Scan the QR once; a background service stays connected.
- `phone-termux/clipreceive.py`: the quick Termux test I used before writing the app.

## Status

Early prototype. Linux (GNOME on Wayland) to Android only.

**Security:** the token in the QR never crosses the network. The phone proves it has it by answering a random challenge (HMAC-SHA256), and every message is encrypted with AES-256-GCM using a key derived from the token. Works only between devices on the same network.

## Laptop setup (Ubuntu)

```bash
sudo apt install wl-clipboard xclip libnotify-bin python3-venv
mkdir -p ~/clipsend && cd ~/clipsend
python3 -m venv .venv
.venv/bin/pip install websockets qrcode cryptography
.venv/bin/python laptop/clipsend.py serve
```

Then add custom keyboard shortcuts in Settings:

| Shortcut | Command | Sends |
|---|---|---|
| Ctrl+Alt+C | `~/clipsend/.venv/bin/python ~/clipsend/laptop/clipsend.py send` | Highlighted text |
| Ctrl+Alt+X | `~/clipsend/.venv/bin/python ~/clipsend/laptop/clipsend.py send --clipboard` | What you copied |

## Phone

Download `clipsend.apk` from [Releases](../../releases/tag/latest), install it, tap **Scan laptop QR**.
