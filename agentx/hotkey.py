"""Hotkeys that work from anywhere in Windows."""
from __future__ import annotations

import ctypes
import threading
from ctypes import wintypes
from typing import Callable

_CTRL_ALT_ONCE, _WM_HOTKEY = 0x1 | 0x2 | 0x4000, 0x0312


def listen(letter: str, pressed: Callable[[], None]) -> bool:
    """Call `pressed` on Ctrl+Alt+letter. False if another program already owns it."""
    ready, ok = threading.Event(), []

    def loop():
        user32 = ctypes.windll.user32
        ok.append(bool(user32.RegisterHotKey(None, 1, _CTRL_ALT_ONCE, ord(letter))))
        ready.set()
        msg = wintypes.MSG()
        while ok[0] and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == _WM_HOTKEY:
                pressed()

    threading.Thread(target=loop, daemon=True).start()
    return ready.wait(3) and ok[0]
