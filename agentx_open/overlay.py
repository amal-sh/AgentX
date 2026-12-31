"""The light at the edge of the screen while the model uses it, and a ring where it is going to click.

Small windows of our own, drawn over everything. They can't be clicked, never get the keyboard, and the model never sees them.
They belong to this program, so they are gone when it ends, however it ends."""
from __future__ import annotations

import ctypes
import math
import threading
import time
from ctypes import wintypes
from typing import Callable

COLOURS = {"Lavender": ("#9a7dff", "#ffa000"), "Retro": ("#f3701e", "#f2c200"), "Gold": ("#e6b422", "#ff7a1a")}  # working, and waiting for an answer
WIDE, LINE, RING = 26, 2.5, 22  # the light, its bright line and the ring, in units of 1/96 inch
FADE, SWEEP = 0.3, 0.9  # seconds
OFF, WORK, ASK = "off", "work", "ask"


def mode(state: dict) -> str:
    """What the light shows for this state of the bar. Nothing at the end: the bar says how it went."""
    return ASK if state["question"] else WORK if state["busy"] else OFF


def strength(far: float, wide: float, line: float) -> int:
    """How strong the light is this far from the edge of the screen: 0 to 255."""
    return 235 if far < line else round(150 * max(0.0, 1 - (far - line) / (wide - line)) ** 2)


def _dot(colour: str, alpha: int) -> bytes:
    """One dot as Windows wants it: blue, green, red, each already mixed with alpha."""
    return bytes([*(int(colour[i:i + 2], 16) * alpha // 255 for i in (5, 3, 1)), alpha])


def edge(colour: str, wide: int, high: int, deep: int, line: float) -> list[tuple[int, int, int, int, bytes]]:
    """The four sides: left, top, width, height, dots."""
    dots = [_dot(colour, strength(n, deep, line)) for n in range(deep)]
    rows = []
    for y in range(deep):
        corner = [dots[min(x, y)] for x in range(deep)]
        rows.append(b"".join(corner) + dots[y] * (wide - 2 * deep) + b"".join(reversed(corner)))
    tall = high - 2 * deep
    return [(0, 0, wide, deep, b"".join(rows)), (0, high - deep, wide, deep, b"".join(reversed(rows))),
            (0, deep, deep, tall, b"".join(dots) * tall), (wide - deep, deep, deep, tall, b"".join(reversed(dots)) * tall)]


def wave(colour: str, wide: int, high: int) -> bytes:
    return b"".join(_dot(colour, round(85 * math.sin(math.pi * (x + 0.5) / wide) ** 2)) for x in range(wide)) * high


def ring(colour: str, size: int, line: float) -> bytes:
    out, middle = [], (size - 1) / 2
    for y in range(size):
        for x in range(size):
            off = abs(math.hypot(x - middle, y - middle) - (middle - line * 1.5))
            out.append(_dot(colour, round(255 * max(0.0, min(1.0, line - off)))))
    return b"".join(out)


class _Blend(ctypes.Structure):
    _fields_ = [("op", ctypes.c_byte), ("flags", ctypes.c_byte), ("alpha", ctypes.c_ubyte), ("format", ctypes.c_byte)]


class _Pane:
    """One see-through window with a picture on it."""

    def __init__(self, api: "_Api", left: int, top: int, wide: int, high: int, dots: bytes):
        self._api, self._at, self._size, self.alpha = api, (left, top), (wide, high), -1
        # layered, see-through for clicks, without a taskbar button, never active, always on top
        self.hwnd = api.user.CreateWindowExW(0x80000 | 0x20 | 0x80 | 0x8000000 | 0x8, "STATIC", None, 0x80000000, left, top, wide, high, None, None, None, None)
        head = (ctypes.c_byte * 40)()
        ctypes.memmove(head, b"".join(n.to_bytes(4, "little", signed=True) for n in (40, wide, -high)) + (1).to_bytes(2, "little") + (32).to_bytes(2, "little"), 16)
        bits = ctypes.c_void_p()
        self._dc = api.gdi.CreateCompatibleDC(None)
        self._bitmap = api.gdi.CreateDIBSection(None, head, 0, ctypes.byref(bits), None, 0)
        if not self.hwnd or not bits:
            raise OSError("no room for the picture")
        self._old = api.gdi.SelectObject(self._dc, self._bitmap)
        ctypes.memmove(bits, dots, len(dots))

    def show(self, alpha: float) -> None:
        """0 hides it."""
        alpha = round(255 * max(0.0, min(1.0, alpha)))
        if alpha == self.alpha:
            return
        self.alpha = alpha
        if alpha:
            self._api.user.UpdateLayeredWindow(self.hwnd, None, ctypes.byref(wintypes.POINT(*self._at)), ctypes.byref(wintypes.SIZE(*self._size)), self._dc, ctypes.byref(wintypes.POINT(0, 0)), 0, ctypes.byref(_Blend(0, 0, alpha, 1)), 2)
        self._api.user.ShowWindow(self.hwnd, 8 if alpha else 0)

    def move(self, left: int, top: int) -> None:
        if (left, top) != self._at:
            self._at = left, top
            self._api.user.SetWindowPos(self.hwnd, None, left, top, 0, 0, 0x1 | 0x4 | 0x10)

    def close(self) -> None:
        self._api.user.DestroyWindow(self.hwnd)
        self._api.gdi.SelectObject(self._dc, self._old)
        self._api.gdi.DeleteObject(self._bitmap)
        self._api.gdi.DeleteDC(self._dc)


class _Api:
    def __init__(self):
        self.user, self.gdi, self.dwm = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32"), ctypes.WinDLL("dwmapi")
        handle, number, pointer = wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p
        for lib, name, result, args in (
                (self.user, "CreateWindowExW", handle, [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, number, number, number, number, handle, handle, handle, pointer]),
                (self.user, "UpdateLayeredWindow", wintypes.BOOL, [handle, handle, pointer, pointer, handle, pointer, wintypes.DWORD, pointer, wintypes.DWORD]),
                (self.user, "ShowWindow", wintypes.BOOL, [handle, number]), (self.user, "DestroyWindow", wintypes.BOOL, [handle]),
                (self.user, "SetWindowPos", wintypes.BOOL, [handle, handle, number, number, number, number, wintypes.UINT]),
                (self.gdi, "CreateCompatibleDC", handle, [handle]), (self.gdi, "DeleteDC", wintypes.BOOL, [handle]), (self.gdi, "DeleteObject", wintypes.BOOL, [handle]),
                (self.gdi, "SelectObject", handle, [handle, handle]), (self.gdi, "CreateDIBSection", handle, [handle, pointer, wintypes.UINT, pointer, handle, wintypes.DWORD])):
            getattr(lib, name).restype, getattr(lib, name).argtypes = result, args

    def pump(self) -> None:
        """Windows wants every window to answer its messages."""
        message = wintypes.MSG()
        while self.user.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
            self.user.DispatchMessageW(ctypes.byref(message))

    def motion(self) -> bool:
        """Whether this person has animations switched on in Windows."""
        on = wintypes.BOOL(True)
        self.user.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0)
        return bool(on.value)


class Overlay:
    """tell() and mark() can be called from any thread. The windows live in one of their own."""

    def __init__(self, area: Callable[[], tuple[int, int, int, int, float]], stopped: Callable[[], bool] = lambda: False):
        """area: left, top, right, bottom and scale of the screen that it belongs to."""
        self._area, self._stopped = area, stopped
        self._mode, self._theme, self._since, self._spot = OFF, "Lavender", 0.0, None
        self._wake, self.alive = threading.Event(), True
        threading.Thread(target=self._run, daemon=True).start()

    def tell(self, state: dict) -> None:
        now = mode(state)
        if now != self._mode:
            self._since = time.monotonic()
        self._mode, self._theme = now, state["theme"]
        self._wake.set()

    def mark(self, spot: tuple[int, int] | None = None) -> None:
        """The place on the screen that is going to be clicked."""
        self._spot = spot
        self._wake.set()

    def close(self) -> None:
        self.alive = False
        self._wake.set()

    def _run(self) -> None:
        try:
            self._live(_Api())
        except Exception:
            self.alive = False  # only decoration: the app works without it

    def _live(self, api: _Api) -> None:
        sides: list[_Pane] = []
        sweep = target = None
        made, level, moving, began, last = None, 0.0, True, 0.0, time.monotonic()
        try:
            while self.alive:
                api.pump()
                now, what, spot = time.monotonic(), self._mode, self._spot
                if self._stopped():
                    what, level = OFF, 0.0  # at once
                if what != OFF:
                    theme = COLOURS.get(self._theme, COLOURS["Lavender"])
                    colour = theme[what == ASK]
                    if made is None:  # a new request
                        moving = api.motion()
                    if made != colour:
                        left, top, right, bottom, scale = self._area()
                        fresh = [_Pane(api, left + x, top + y, w, h, dots) for x, y, w, h, dots in edge(colour, right - left, bottom - top, round(WIDE * scale), LINE * scale)]
                        for pane in fresh:
                            pane.show(level)
                        for pane in sides:
                            pane.close()
                        sides = fresh
                        if made is None and moving:
                            wide = (right - left) * 3 // 10
                            sweep, began = (_Pane(api, left, top, wide, bottom - top, wave(colour, wide, bottom - top)), left, top, right - left - wide), time.monotonic()
                        if target:
                            target[0].close()
                            target = None
                        made = colour
                    if spot and what in (WORK, ASK) and (not target or target[1] != spot):
                        if target:
                            target[0].close()
                        size = round(2 * RING * scale)
                        target = _Pane(api, spot[0] - size // 2, spot[1] - size // 2, size, size, ring(colour, size, LINE * scale)), spot
                if target and (not spot or what not in (WORK, ASK)):
                    target[0].close()
                    target = None
                step = (now - last) / FADE if moving else 1
                last = now
                level = min(1.0, level + step) if what != OFF else max(0.0, level - step)
                breath = 0.72 + 0.28 * math.cos((now - self._since) * 2.6) if what == ASK and moving and level == 1 else 1
                for pane in sides:
                    pane.show(level * breath)
                if target:
                    target[0].show(breath)
                if sweep:
                    part = (now - began) / SWEEP
                    if part >= 1 or what == OFF:
                        sweep[0].close()
                        sweep = None
                    else:
                        sweep[0].move(sweep[1] + round(sweep[3] * part), sweep[2])
                        sweep[0].show(min(1, part * 5, (1 - part) * 5))
                if what == OFF and not level and sides:
                    for pane in sides:
                        pane.close()
                    sides, made = [], None
                if sweep:
                    api.dwm.DwmFlush()  # until the next picture of the screen
                    continue
                self._wake.wait(0.03 if 0 < level < 1 else 0.07 if what == ASK and moving else 0.1 if sides else 0.5)
                self._wake.clear()
        finally:
            for pane in [*sides, *([sweep[0]] if sweep else []), *([target[0]] if target else [])]:
                pane.close()
