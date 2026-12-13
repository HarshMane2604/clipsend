#!/usr/bin/env python3
"""clipsend: send copied text and links from Ubuntu (GNOME/Wayland) to your phone, encrypted.

Usage:
  clipsend.py serve              # run in a terminal; shows a QR for the phone
  clipsend.py send               # shortcut: sends the SELECTED text (falls back to the clipboard)
  clipsend.py send --clipboard   # shortcut: sends what you copied with Ctrl+C or "Copy link"
  clipsend.py pair               # opens a page with the QR code to pair your phone
"""
import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import subprocess
import sys
from pathlib import Path

PHONE_PORT = 8765          # phone connects here over Wi-Fi
LOCAL_PORT = 8766          # the shortcut talks to the server here (this laptop only)
BEACON_PORT = 8767         # laptop announces its current address here (UDP broadcast)
TOKEN_FILE = Path.home() / ".config" / "clipsend" / "token"
URL_RE = re.compile(r"^https?://\S+$")
MAX_LEN = 100_000          # characters; about 25 pages of text


def get_token() -> str:
    """Secret shared with the phone through the QR code. Created once, then reused."""
    if TOKEN_FILE.exists():
        return TOKEN_FILE.read_text().strip()
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(16)
    TOKEN_FILE.write_text(token)
    TOKEN_FILE.chmod(0o600)
    return token


def derive_keys(token: str) -> tuple[bytes, bytes]:
    """Two separate keys from the pairing token: one to encrypt, one to prove identity."""
    enc = hmac.new(token.encode(), b"clipsend-v2 encryption", hashlib.sha256).digest()
    auth = hmac.new(token.encode(), b"clipsend-v2 auth", hashlib.sha256).digest()
    return enc, auth


def lan_ip() -> str:
    """This laptop's address on the Wi-Fi network (no packet is actually sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    finally:
        s.close()


def read_clipboard(selection: str = "clipboard") -> str:
    """Read the clipboard or the primary selection (the text currently highlighted).

    Tries the Wayland tool first, then falls back to xclip through XWayland.
    """
    if selection == "primary":
        cmds = (["wl-paste", "--primary", "--no-newline"], ["xclip", "-o", "-selection", "primary"])
    else:
        cmds = (["wl-paste", "--no-newline"], ["xclip", "-o", "-selection", "clipboard"])
    for cmd in cmds:
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=2)
            if r.returncode == 0 and r.stdout.strip():
                return r.stdout.strip()
        except (FileNotFoundError, subprocess.TimeoutExpired):
            continue
    return ""


def notify(msg: str) -> None:
    """Desktop notification. The Windows app replaces this with a tray balloon."""
    try:
        subprocess.run(["notify-send", "-t", "1500", "clipsend", msg], check=False)
    except FileNotFoundError:
        pass


# The Windows tray app sets this to update its status. Called with the number of phones.
on_phones_changed = None


def _phones_changed(count: int) -> None:
    if on_phones_changed:
        try:
            on_phones_changed(count)
        except Exception:
            pass


async def announce(token: str) -> None:
    """Broadcast this laptop's current address every 2 s, signed with the token.

    If Wi-Fi or the hotspot reconnects and the laptop gets a new address, the phone
    hears this, checks the signature, and reconnects without a new QR scan.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    last_ip = None
    while True:
        try:
            ip = lan_ip()
            if last_ip and ip != last_ip:
                print(f"🌐 Laptop address changed to {ip}. The phone will find it by itself.")
            last_ip = ip
            payload = json.dumps({"app": "clipsend", "ip": ip, "port": PHONE_PORT},
                                 separators=(",", ":"))
            sig = hmac.new(token.encode(), payload.encode(), hashlib.sha256).hexdigest()
            sock.sendto(json.dumps({"p": payload, "s": sig}).encode(),
                        ("255.255.255.255", BEACON_PORT))
        except OSError:
            pass  # no network right now (e.g. hotspot reconnecting); try again shortly
        await asyncio.sleep(2)


# ---------------------------------------------------------------- server ----

async def serve() -> None:
    import qrcode
    from websockets.asyncio.server import serve as ws_serve

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    token = get_token()
    enc_key, auth_key = derive_keys(token)
    aes = AESGCM(enc_key)
    phones = set()

    def seal(obj: dict) -> str:
        """Encrypt a message with AES-256-GCM. A fresh random nonce every time."""
        nonce = os.urandom(12)
        ct = aes.encrypt(nonce, json.dumps(obj).encode(), None)
        return json.dumps({"type": "sealed",
                           "n": base64.b64encode(nonce).decode(),
                           "c": base64.b64encode(ct).decode()})

    async def phone_handler(ws):
        # Challenge-response: the phone proves it has the token without ever sending it.
        challenge = secrets.token_hex(16)
        await ws.send(json.dumps({"type": "hello", "v": 2, "challenge": challenge}))
        try:
            reply = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
            answer = str(reply.get("auth", ""))
        except Exception:
            answer = ""
        expected = hmac.new(auth_key, challenge.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(answer, expected):
            print("🚫 Rejected a device that doesn't have the key (old app or wrong QR?)")
            await ws.close(code=4001, reason="bad key")
            return
        phones.add(ws)
        _phones_changed(len(phones))
        print(f"📱 Phone connected ({len(phones)})")
        notify("📱 Phone connected")
        try:
            await ws.wait_closed()
        finally:
            phones.discard(ws)
            _phones_changed(len(phones))
            print("📱 Phone disconnected")

    async def local_handler(reader, writer):
        text = (await reader.read()).decode(errors="ignore").strip()
        if not text:
            writer.write(b"Nothing to send")
        elif len(text) > MAX_LEN:
            print(f"⏭  Skipped: too long ({len(text):,} characters)")
            writer.write(b"Skipped: text too long")
        else:
            is_link = bool(URL_RE.match(text))
            if is_link:
                print(f"🔗 {text}")
            else:
                # Show only a short preview, so passwords or OTPs never fill the screen.
                preview = text.replace("\n", " ")[:12]
                print(f"📝 Text, {len(text):,} chars: {preview}…")
            msg = seal({"type": "link" if is_link else "text", "text": text})
            for ws in list(phones):
                try:
                    await ws.send(msg)
                except Exception:
                    phones.discard(ws)
            kind = "Link" if is_link else "Text"
            reply = f"{kind} sent to phone" if phones else f"{kind} received (no phone connected)"
            writer.write(reply.encode())
        await writer.drain()
        writer.close()

    # Show the QR only in a real terminal. As a background service the output goes to
    # the system log, and the token shouldn't end up there. Use `clipsend pair` instead.
    if sys.stdout is not None and sys.stdout.isatty():
        url = f"ws://{lan_ip()}:{PHONE_PORT}/?t={token}"
        qr = qrcode.QRCode(border=1)
        qr.add_data(url)
        qr.make()
        qr.print_ascii(invert=True)
        print(f"\nPhone address:\n{url}\n")

    local = await asyncio.start_server(local_handler, "127.0.0.1", LOCAL_PORT)
    async with ws_serve(phone_handler, "0.0.0.0", PHONE_PORT), local:
        print("Ready (encrypted). Copy any text or link and press your shortcut. Ctrl+C to stop.")
        await announce(token)


# ------------------------------------------------------------------ pair ----

PAIR_PAGE = Path.home() / ".local" / "share" / "clipsend" / "pair.html"


def pair() -> None:
    """Open a page with the pairing QR code in the default browser."""
    import html
    import qrcode
    import qrcode.image.svg

    try:
        ip = lan_ip()
    except OSError:
        notify("Connect to Wi-Fi first, then open ClipSend again")
        return
    url = f"ws://{ip}:{PHONE_PORT}/?t={get_token()}"
    svg = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, box_size=12, border=2)
    svg_text = svg.to_string(encoding="unicode")

    page = f"""<!doctype html><html><head><meta charset="utf-8"><title>ClipSend: pair your phone</title>
<style>
  body {{ font-family: system-ui, sans-serif; background:#f5efe6; color:#2b211a;
         display:flex; flex-direction:column; align-items:center; padding:40px 20px; margin:0; }}
  .card {{ background:#fff; border-radius:20px; padding:28px; box-shadow:0 4px 24px #0001; text-align:center; }}
  .card svg {{ width:300px; height:300px; }}
  h1 {{ margin:0 0 6px; font-size:26px; }} p {{ margin:6px 0; color:#6b5a4a; }}
  ol {{ text-align:left; max-width:420px; line-height:1.7; }}
  .ip {{ font-family: ui-monospace, monospace; font-size:13px; color:#9a8572; }}
</style></head><body>
<h1>Pair your phone</h1><p>Open the ClipSend app and tap <b>Scan laptop QR</b>.</p>
<div class="card">{svg_text}<p class="ip">Laptop address: {html.escape(ip)}</p></div>
<ol>
  <li>Phone and laptop on the same Wi-Fi (or laptop on your phone's hotspot).</li>
  <li>Select text, press <b>Ctrl+Alt+C</b>. It lands on your phone.</li>
  <li><b>Ctrl+Alt+X</b> sends what you copied with Ctrl+C or "Copy link".</li>
</ol>
<p>Keep this QR private: it's the key to your clipboard. You can close this page after pairing.</p>
</body></html>"""
    PAIR_PAGE.parent.mkdir(parents=True, exist_ok=True)
    PAIR_PAGE.write_text(page)
    PAIR_PAGE.chmod(0o600)
    if sys.platform == "win32":
        os.startfile(PAIR_PAGE)  # noqa: opens in the default browser
    else:
        subprocess.Popen(["xdg-open", str(PAIR_PAGE)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ------------------------------------------------------------------ send ----

def send(clipboard_only: bool = False) -> None:
    # Default: the highlighted text, so you don't need Ctrl+C first.
    # If nothing is highlighted, fall back to the normal clipboard.
    text = "" if clipboard_only else read_clipboard("primary")
    if not text:
        text = read_clipboard("clipboard")
    if not text:
        notify("Nothing selected or copied")
        return
    notify(send_text(text))


def send_text(text: str) -> str:
    """Hand text to the running server, which encrypts it and sends it to the phone."""
    try:
        with socket.create_connection(("127.0.0.1", LOCAL_PORT), timeout=2) as s:
            s.sendall(text.encode())
            s.shutdown(socket.SHUT_WR)
            return s.recv(128).decode(errors="ignore").strip()
    except OSError:
        return "ClipSend isn't running"


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "serve":
        try:
            asyncio.run(serve())
        except KeyboardInterrupt:
            print("\nStopped.")
    elif cmd == "pair":
        pair()
    elif cmd == "send":
        send(clipboard_only="--clipboard" in sys.argv[2:])
    else:
        print(__doc__)
