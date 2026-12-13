"""Windows-only checks for the parts of the tray app that don't need a person:
clipboard read, snapshot and restore, and that the restore is kept out of history."""
import sys
import time
from pathlib import Path

import win32clipboard
import win32con

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "windows"))
import clipsend_win as app  # noqa: E402


def set_text(t: str) -> None:
    win32clipboard.OpenClipboard()
    win32clipboard.EmptyClipboard()
    win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, t)
    win32clipboard.CloseClipboard()


set_text("my earlier copy 🔑")
saved = app.snapshot_clipboard()
assert saved == ("text", "my earlier copy 🔑"), saved
print("ok  snapshot of a text clipboard")

before = win32clipboard.GetClipboardSequenceNumber()
set_text("the selection that went to the phone")
assert win32clipboard.GetClipboardSequenceNumber() != before
assert app.read_clipboard_text() == "the selection that went to the phone"
print("ok  sequence number changes on copy, and the new text reads back")

app.restore_clipboard(saved)
time.sleep(0.1)
assert app.read_clipboard_text() == "my earlier copy 🔑"
win32clipboard.OpenClipboard()
excluded = win32clipboard.IsClipboardFormatAvailable(
    win32clipboard.RegisterClipboardFormat("ExcludeClipboardContentFromMonitorProcessing"))
win32clipboard.CloseClipboard()
assert excluded
print("ok  previous clipboard restored, marked to stay out of Win+V history")

win32clipboard.OpenClipboard()
win32clipboard.EmptyClipboard()
win32clipboard.CloseClipboard()
assert app.snapshot_clipboard() == ("empty", None)
app.restore_clipboard(("empty", None))
assert app.read_clipboard_text() == ""
print("ok  empty clipboard stays empty")
print("ALL PASSED")
