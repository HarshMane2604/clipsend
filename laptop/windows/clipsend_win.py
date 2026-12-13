"""ClipSend for Windows: a tray app.

- Ctrl+Alt+C: copies the selected text for you, sends it to your phone, then puts
  your previous clipboard back.
- Ctrl+Alt+X: sends what you already copied.
- Tray menu: status, Pair phone, Start with Windows, Quit.

Reuses the encrypted server from ../clipsend.py. Built into ClipSend.exe by CI.
"""
import asyncio
import ctypes
import logging
import ctypes.wintypes as wt
import sys
import threading
import time
import winreg
from pathlib import Path

import pystray
import win32clipboard
import win32con
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import clipsend as core  # noqa: E402

APP = "ClipSend"
user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

MOD_ALT, MOD_CONTROL, MOD_NOREPEAT = 0x0001, 0x0002, 0x4000
VK_CONTROL, VK_MENU, VK_SHIFT, VK_LWIN, VK_RWIN = 0x11, 0x12, 0x10, 0x5B, 0x5C
VK_C, VK_X = 0x43, 0x58
WM_HOTKEY = 0x0312
KEYEVENTF_KEYUP = 0x0002
HOTKEY_SEND_SELECTION, HOTKEY_SEND_CLIPBOARD = 1, 2

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
FIRST_RUN_FLAG = Path.home() / ".config" / "clipsend" / "windows-setup-done"
LOG_FILE = Path.home() / ".config" / "clipsend" / "windows.log"
log = logging.getLogger("clipsend")

icon: pystray.Icon | None = None
phones_connected = 0


# ------------------------------------------------------------- notifications --

def notify(msg: str) -> None:
    if icon is not None:
        try:
            icon.notify(msg, APP)
        except Exception:
            pass


def on_phones_changed(count: int) -> None:
    global phones_connected
    phones_connected = count
    if icon is not None:
        icon.title = f"{APP}: phone connected" if count else f"{APP}: waiting for phone"
        icon.update_menu()


# ----------------------------------------------------------------- clipboard --

def _open_clipboard() -> bool:
    for _ in range(20):                      # another app may hold it for a moment
        try:
            win32clipboard.OpenClipboard()
            return True
        except Exception:
            time.sleep(0.03)
    return False


def read_clipboard_text() -> str:
    if not _open_clipboard():
        return ""
    try:
        if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
            return win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT) or ""
        return ""
    finally:
        win32clipboard.CloseClipboard()


def snapshot_clipboard():
    """What to put back afterwards: ('text', str), ('empty', None), or None if we can't restore it."""
    if not _open_clipboard():
        return None
    try:
        for fmt in (win32con.CF_HDROP, win32con.CF_DIB, win32con.CF_BITMAP):
            if win32clipboard.IsClipboardFormatAvailable(fmt):
                return None                  # files or an image: v1 leaves these alone
        if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
            return ("text", win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT))
        return ("empty", None)
    finally:
        win32clipboard.CloseClipboard()


def restore_clipboard(saved) -> None:
    if not _open_clipboard():
        return
    try:
        win32clipboard.EmptyClipboard()
        if saved[0] == "text":
            win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, saved[1])
            # Keep the restore out of Win+V history, so it isn't listed twice.
            for name in ("ExcludeClipboardContentFromMonitorProcessing", "CanIncludeInClipboardHistory"):
                fmt = win32clipboard.RegisterClipboardFormat(name)
                win32clipboard.SetClipboardData(fmt, b"\x00\x00\x00\x00")
    finally:
        win32clipboard.CloseClipboard()


# ----------------------------------------------------------------- keyboard --

def _key_down(vk: int) -> bool:
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


def _wait_for_keys_released(timeout: float = 1.0) -> None:
    """The user is still holding Ctrl+Alt+C; pressing Ctrl+C now would become Ctrl+Alt+C."""
    end = time.time() + timeout
    while time.time() < end and any(_key_down(k) for k in (VK_CONTROL, VK_MENU, VK_SHIFT, VK_LWIN, VK_RWIN, VK_C)):
        time.sleep(0.01)


def _press_ctrl_c() -> None:
    user32.keybd_event(VK_CONTROL, 0, 0, 0)
    user32.keybd_event(VK_C, 0, 0, 0)
    user32.keybd_event(VK_C, 0, KEYEVENTF_KEYUP, 0)
    user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)


def send_selection() -> None:
    _wait_for_keys_released()
    saved = snapshot_clipboard()
    before = win32clipboard.GetClipboardSequenceNumber()
    _press_ctrl_c()

    end = time.time() + 0.6                  # wait for the app to finish copying
    while time.time() < end and win32clipboard.GetClipboardSequenceNumber() == before:
        time.sleep(0.02)
    if win32clipboard.GetClipboardSequenceNumber() == before:
        notify("Nothing selected. Select text, then press Ctrl+Alt+C")
        return
    time.sleep(0.05)
    text = read_clipboard_text()

    if saved is not None:
        restore_clipboard(saved)
    if not text.strip():
        notify("The selection isn't text")
        return
    reply = core.send_text(text)
    if saved is None:
        reply += " (your clipboard had an image or files, so it now holds the selection)"
    notify(reply)


def send_clipboard() -> None:
    text = read_clipboard_text()
    notify(core.send_text(text) if text.strip() else "Nothing copied")


def hotkey_loop() -> None:
    """RegisterHotKey delivers WM_HOTKEY to the thread that registered it."""
    try:
        _hotkey_loop()
    except Exception:
        log.exception("hotkey loop crashed")


def _hotkey_loop() -> None:
    ok_c = user32.RegisterHotKey(None, HOTKEY_SEND_SELECTION, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_C)
    ok_x = user32.RegisterHotKey(None, HOTKEY_SEND_CLIPBOARD, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_X)
    taken = [k for k, ok in (("Ctrl+Alt+C", ok_c), ("Ctrl+Alt+X", ok_x)) if not ok]
    log.info("hotkeys registered: C=%s X=%s", bool(ok_c), bool(ok_x))
    if taken:
        notify(f"{' and '.join(taken)} is already used by another app")
    msg = wt.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        if msg.message == WM_HOTKEY:
            action = send_selection if msg.wParam == HOTKEY_SEND_SELECTION else send_clipboard
            threading.Thread(target=action, daemon=True).start()


# ---------------------------------------------------------------- autostart --

def _exe_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    return f'"{sys.executable}" "{Path(__file__).resolve()}"'


def autostart_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP)
            return True
    except OSError:
        return False


def set_autostart(on: bool) -> None:
    """Never fatal: if Windows refuses, ClipSend still runs, it just won't start at login."""
    try:
        # CreateKeyEx also opens the key, and creates it on a fresh profile where it's missing.
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if on:
                winreg.SetValueEx(k, APP, 0, winreg.REG_SZ, _exe_command())
            else:
                try:
                    winreg.DeleteValue(k, APP)
                except OSError:
                    pass
    except OSError:
        log.exception("could not change 'Start with Windows'")
        notify("Couldn't change 'Start with Windows'. ClipSend still works.")


# --------------------------------------------------------------------- tray --

def make_icon_image() -> Image.Image:
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((12, 10, 52, 58), radius=8, fill=(181, 101, 29))       # board
    d.rounded_rectangle((22, 4, 42, 16), radius=4, fill=(90, 50, 20))          # clip
    for y in (26, 35, 44):
        d.line((20, y, 44, y), fill=(255, 244, 230), width=4)                  # lines of text
    return img


def build_menu() -> pystray.Menu:
    def toggle_autostart(_icon, _item):
        set_autostart(not autostart_enabled())

    def quit_app(_icon, _item):
        _icon.stop()

    return pystray.Menu(
        pystray.MenuItem(lambda _: "Phone connected 🔒" if phones_connected else "Waiting for phone…",
                         None, enabled=False),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Pair phone (show QR)", lambda *_: core.pair(), default=True),
        pystray.MenuItem("Start with Windows", toggle_autostart, checked=lambda _: autostart_enabled()),
        pystray.MenuItem("Quit", quit_app),
    )


def run_server() -> None:
    log.info("starting server")
    try:
        asyncio.run(core.serve())
    except OSError:
        log.exception("server could not start")
        notify("ClipSend couldn't start: another copy may already be running")
    except Exception:
        log.exception("server crashed")


def main() -> None:
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=LOG_FILE, level=logging.INFO, encoding="utf-8",
                        format="%(asctime)s %(levelname)s %(message)s")
    sys.excepthook = lambda *exc: log.error("uncaught error", exc_info=exc)
    log.info("ClipSend for Windows starting")
    try:
        _main()
    except Exception:
        log.exception("ClipSend stopped with an error")
        raise


def _main() -> None:
    global icon
    # Only one copy at a time (both would need the same ports).
    kernel32.CreateMutexW(None, False, "Local\\ClipSendSingleInstance")
    if kernel32.GetLastError() == 183:       # ERROR_ALREADY_EXISTS
        user32.MessageBoxW(None, "ClipSend is already running. Look for its icon by the clock.", APP, 0x40)
        return

    core.notify = notify
    core.on_phones_changed = on_phones_changed

    first_run = not FIRST_RUN_FLAG.exists()
    if first_run:
        set_autostart(True)
        FIRST_RUN_FLAG.parent.mkdir(parents=True, exist_ok=True)
        FIRST_RUN_FLAG.write_text("1")

    threading.Thread(target=run_server, daemon=True).start()
    threading.Thread(target=hotkey_loop, daemon=True).start()

    def on_ready(i: pystray.Icon) -> None:
        i.visible = True
        if first_run:
            notify("ClipSend is running. Opening the pairing page…")
            time.sleep(1.5)
            core.pair()
        else:
            notify("ClipSend is running in the tray")

    icon = pystray.Icon(APP, make_icon_image(), f"{APP}: waiting for phone", build_menu())
    log.info("showing tray icon")
    icon.run(setup=on_ready)
    log.info("quit from tray")


if __name__ == "__main__":
    main()
