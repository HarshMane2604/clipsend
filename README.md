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
git clone https://github.com/HarshMane2604/clipsend.git
cd clipsend/laptop
./install.sh
```

That's it. ClipSend now runs in the background and starts at every login, with no terminal needed.

| Shortcut | Sends |
|---|---|
| Ctrl+Alt+C | The text you've highlighted |
| Ctrl+Alt+X | What you copied with Ctrl+C or a "Copy link" button |

To pair a phone later, open **ClipSend** from the app menu (or run `clipsend pair`).
To update, `git pull` and run `./install.sh` again. To remove it, run `./uninstall.sh`.

## Phone

Download `clipsend.apk` from [Releases](../../releases/tag/latest), install it, tap **Scan laptop QR**.
