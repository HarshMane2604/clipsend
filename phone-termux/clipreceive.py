#!/usr/bin/env python3
"""clipreceive - Stage 2 test: run in Termux on the phone.

Receives text from clipsend on the laptop and puts it on the phone's clipboard.

Usage:
  python clipreceive.py "ws://LAPTOP_IP:8765/?t=TOKEN"
"""
import asyncio
import json
import subprocess
import sys

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed


def set_clipboard(text: str) -> None:
    # termux-clipboard-set comes from the termux-api package plus the Termux:API app.
    subprocess.run(["termux-clipboard-set"], input=text, text=True, check=False)


def toast(msg: str) -> None:
    subprocess.run(["termux-toast", "-s", msg], check=False)


async def main(url: str) -> None:
    while True:
        try:
            async with connect(url, ping_interval=20) as ws:
                print("✅ Connected to laptop. Waiting for text...")
                async for raw in ws:
                    msg = json.loads(raw)
                    text = msg.get("text", "")
                    if not text:
                        continue
                    set_clipboard(text)
                    kind = "Link" if msg.get("type") == "link" else "Text"
                    print(f"📋 {kind} copied ({len(text)} chars)")
                    toast(f"{kind} copied from laptop")
        except ConnectionClosed as e:
            if e.rcvd and e.rcvd.code == 4001:
                print("❌ Wrong token. Scan the QR again and use the new address.")
                return
            print("Connection lost, retrying in 3 s...")
        except OSError as e:
            print(f"Can't reach laptop ({e.strerror or e}). Same Wi-Fi? Retrying in 3 s...")
        await asyncio.sleep(3)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not sys.argv[1].startswith("ws://"):
        print(__doc__)
        sys.exit(1)
    try:
        asyncio.run(main(sys.argv[1]))
    except KeyboardInterrupt:
        print("\nStopped.")
