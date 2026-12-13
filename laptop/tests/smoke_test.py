"""End-to-end check of the laptop server, run in CI on Linux and Windows.

Starts `clipsend.py serve` with a throwaway home folder, connects as the phone
(challenge-response + AES-GCM), sends text through the shortcut port, and checks:
  - the phone decrypts exactly what was sent
  - a client without the key is rejected
  - the plain text never appears on the wire
"""
import asyncio
import base64
import hashlib
import hmac
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from websockets.asyncio.client import connect

LAPTOP = Path(__file__).resolve().parents[1]


def push(text: str) -> str:
    with socket.create_connection(("127.0.0.1", 8766), timeout=3) as s:
        s.sendall(text.encode())
        s.shutdown(socket.SHUT_WR)
        return s.recv(128).decode()


async def run(token: str) -> None:
    enc = hmac.new(token.encode(), b"clipsend-v2 encryption", hashlib.sha256).digest()
    auth = hmac.new(token.encode(), b"clipsend-v2 auth", hashlib.sha256).digest()

    # 1. A device without the key is rejected.
    async with connect("ws://127.0.0.1:8765/") as bad:
        await bad.recv()
        await bad.send(json.dumps({"type": "auth", "auth": "00" * 32}))
        try:
            await asyncio.wait_for(bad.recv(), 3)
            raise AssertionError("client without the key was not rejected")
        except Exception as e:
            assert getattr(getattr(e, "rcvd", None), "code", None) == 4001, f"unexpected: {e!r}"
    print("ok  device without the key is rejected")

    # 2. The real phone gets the text, encrypted.
    async with connect("ws://127.0.0.1:8765/") as ws:
        hello = json.loads(await ws.recv())
        answer = hmac.new(auth, hello["challenge"].encode(), hashlib.sha256).hexdigest()
        await ws.send(json.dumps({"type": "auth", "auth": answer}))
        await asyncio.sleep(0.5)

        for sample in ["https://example.com/a?b=c", "Secret note 🔐\nline two, हिंदी"]:
            reply = await asyncio.get_running_loop().run_in_executor(None, push, sample)
            assert "sent to phone" in reply, reply
            raw = await asyncio.wait_for(ws.recv(), 3)
            assert sample.split()[0] not in raw, "plain text visible on the wire"
            msg = json.loads(raw)
            plain = AESGCM(enc).decrypt(base64.b64decode(msg["n"]), base64.b64decode(msg["c"]), None)
            assert json.loads(plain)["text"] == sample
        print("ok  text and links arrive encrypted and decrypt exactly")


def main() -> int:
    home = tempfile.mkdtemp()
    env = dict(os.environ, HOME=home, USERPROFILE=home, PYTHONIOENCODING="utf-8")
    server = subprocess.Popen([sys.executable, str(LAPTOP / "clipsend.py"), "serve"], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        token_file = Path(home) / ".config" / "clipsend" / "token"
        for _ in range(50):
            if token_file.exists():
                break
            time.sleep(0.2)
        time.sleep(1.5)
        asyncio.run(run(token_file.read_text().strip()))
        print("ALL PASSED")
        return 0
    finally:
        server.terminate()
        try:
            out = server.communicate(timeout=5)[0].decode(errors="replace")
        except Exception:
            out = ""
        print("--- server output ---\n" + out[-1500:])


if __name__ == "__main__":
    sys.exit(main())
