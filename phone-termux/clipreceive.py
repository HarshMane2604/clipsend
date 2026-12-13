#!/usr/bin/env python3
"""clipreceive: Termux test client for clipsend (encrypted protocol, v2).

The Android app replaces this. It's kept as a quick way to test without the app.

Setup in Termux:
  pkg install python python-cryptography termux-api
  pip install websockets

Usage:
  python clipreceive.py "ws://LAPTOP_IP:8765/?t=TOKEN"    (the text in the laptop's QR)
"""
import asyncio
import base64
import hashlib
import hmac
import json
import subprocess
import sys
from urllib.parse import parse_qs, urlsplit, urlunsplit

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed


def derive_keys(token: str) -> tuple[bytes, bytes]:
    enc = hmac.new(token.encode(), b"clipsend-v2 encryption", hashlib.sha256).digest()
    auth = hmac.new(token.encode(), b"clipsend-v2 auth", hashlib.sha256).digest()
    return enc, auth


def set_clipboard(text: str) -> None:
    subprocess.run(["termux-clipboard-set"], input=text, text=True, check=False)


def toast(msg: str) -> None:
    subprocess.run(["termux-toast", "-s", msg], check=False)


async def main(qr_text: str) -> None:
    parts = urlsplit(qr_text)
    token = parse_qs(parts.query)["t"][0]
    url = urlunsplit((parts.scheme, parts.netloc, "/", "", ""))   # the token is never sent
    enc_key, auth_key = derive_keys(token)
    aes = AESGCM(enc_key)

    while True:
        try:
            async with connect(url, ping_interval=20) as ws:
                async for raw in ws:
                    msg = json.loads(raw)
                    if msg.get("type") == "hello":
                        answer = hmac.new(auth_key, msg["challenge"].encode(), hashlib.sha256).hexdigest()
                        await ws.send(json.dumps({"type": "auth", "auth": answer}))
                        print("🔒 Connected to laptop (encrypted). Waiting for text...")
                        continue
                    if msg.get("type") != "sealed":
                        continue
                    try:
                        plain = aes.decrypt(base64.b64decode(msg["n"]), base64.b64decode(msg["c"]), None)
                    except Exception:
                        print("⚠️  Ignored a message that failed decryption")
                        continue
                    inner = json.loads(plain)
                    text = inner.get("text", "")
                    if not text:
                        continue
                    set_clipboard(text)
                    kind = "Link" if inner.get("type") == "link" else "Text"
                    print(f"📋 {kind} copied ({len(text)} chars)")
                    toast(f"{kind} copied from laptop")
        except ConnectionClosed as e:
            if e.rcvd and e.rcvd.code == 4001:
                print("❌ The laptop rejected this key. Scan the QR again.")
                return
            print("Connection lost, retrying in 3 s...")
        except OSError as e:
            print(f"Can't reach laptop ({e.strerror or e}). Same Wi-Fi? Retrying in 3 s...")
        await asyncio.sleep(3)


if __name__ == "__main__":
    if len(sys.argv) != 2 or "?t=" not in sys.argv[1]:
        print(__doc__)
        sys.exit(1)
    try:
        asyncio.run(main(sys.argv[1]))
    except KeyboardInterrupt:
        print("\nStopped.")
