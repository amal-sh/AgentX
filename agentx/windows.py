"""Reads and controls app windows, using Windows itself. No AI, no screenshots."""
from __future__ import annotations

import ctypes
import os
import time
from ctypes import wintypes
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")
version = ctypes.WinDLL("version")

_ENUM = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def _sign(lib, name, result, *args):
    f = getattr(lib, name)
    f.restype, f.argtypes = result, args
    return f


_EnumWindows = _sign(user32, "EnumWindows", wintypes.BOOL, _ENUM, wintypes.LPARAM)
_IsWindow = _sign(user32, "IsWindow", wintypes.BOOL, wintypes.HWND)
_IsVisible = _sign(user32, "IsWindowVisible", wintypes.BOOL, wintypes.HWND)
_IsIconic = _sign(user32, "IsIconic", wintypes.BOOL, wintypes.HWND)
_IsZoomed = _sign(user32, "IsZoomed", wintypes.BOOL, wintypes.HWND)
_Foreground = _sign(user32, "GetForegroundWindow", wintypes.HWND)
_SetForeground = _sign(user32, "SetForegroundWindow", wintypes.BOOL, wintypes.HWND)
_SwitchTo = _sign(user32, "SwitchToThisWindow", None, wintypes.HWND, wintypes.BOOL)
_ShowAsync = _sign(user32, "ShowWindowAsync", wintypes.BOOL, wintypes.HWND, ctypes.c_int)
_MouseEvent = _sign(user32, "mouse_event", None, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                    wintypes.DWORD, ctypes.c_size_t)
_Post = _sign(user32, "PostMessageW", wintypes.BOOL, wintypes.HWND, wintypes.UINT,
              wintypes.WPARAM, wintypes.LPARAM)
_Text = _sign(user32, "GetWindowTextW", ctypes.c_int, wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
_Class = _sign(user32, "GetClassNameW", ctypes.c_int, wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
_ExStyle = _sign(user32, "GetWindowLongW", wintypes.LONG, wintypes.HWND, ctypes.c_int)
_Pid = _sign(user32, "GetWindowThreadProcessId", wintypes.DWORD, wintypes.HWND,
             ctypes.POINTER(wintypes.DWORD))
_OpenProcess = _sign(kernel32, "OpenProcess", wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_CloseHandle = _sign(kernel32, "CloseHandle", wintypes.BOOL, wintypes.HANDLE)
_ImageName = _sign(kernel32, "QueryFullProcessImageNameW", wintypes.BOOL, wintypes.HANDLE,
                   wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
_DwmGet = _sign(dwmapi, "DwmGetWindowAttribute", ctypes.c_long, wintypes.HWND, wintypes.DWORD,
                ctypes.c_void_p, wintypes.DWORD)
_InfoSize = _sign(version, "GetFileVersionInfoSizeW", wintypes.DWORD, wintypes.LPCWSTR, ctypes.c_void_p)
_Info = _sign(version, "GetFileVersionInfoW", wintypes.BOOL, wintypes.LPCWSTR, wintypes.DWORD,
              wintypes.DWORD, ctypes.c_void_p)
_Query = _sign(version, "VerQueryValueW", wintypes.BOOL, ctypes.c_void_p, wintypes.LPCWSTR,
               ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT))

_WM_CLOSE, _TOOL_WINDOW, _CLOAKED = 0x0010, 0x80, 14
_SW = {"minimise": 6, "maximise": 3, "restore": 9}
_DESKTOP_PARTS = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}


@dataclass(frozen=True)
class Window:
    hwnd: int
    pid: int
    title: str
    names: tuple[str, ...]  # what the app is called, e.g. ("chrome", "Google Chrome")


def _string(call, hwnd) -> str:
    buf = ctypes.create_unicode_buffer(512)
    call(hwnd, buf, 512)
    return buf.value


def _pid(hwnd) -> int:
    pid = wintypes.DWORD()
    _Pid(hwnd, ctypes.byref(pid))
    return pid.value


def _exe(pid: int) -> str:
    handle = _OpenProcess(0x1000, False, pid)
    if not handle:
        return ""
    try:
        buf, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        return buf.value if _ImageName(handle, 0, buf, ctypes.byref(size)) else ""
    finally:
        _CloseHandle(handle)


@lru_cache(maxsize=256)
def _description(exe: str) -> str:
    """The app's own name for itself, stored inside its program file."""
    size = _InfoSize(exe, None)
    if not size:
        return ""
    data = ctypes.create_string_buffer(size)
    out, length = ctypes.c_void_p(), wintypes.UINT()
    if not _Info(exe, 0, size, data):
        return ""
    if not _Query(data, r"\VarFileInfo\Translation", ctypes.byref(out), ctypes.byref(length)) or length.value < 4:
        return ""
    lang, page = (ctypes.c_ushort * 2).from_address(out.value)
    key = rf"\StringFileInfo\{lang:04x}{page:04x}\FileDescription"
    if not _Query(data, key, ctypes.byref(out), ctypes.byref(length)) or not length.value:
        return ""
    return ctypes.wstring_at(out.value).strip()


def _shown(hwnd) -> bool:
    """A window the user would recognise as open, including minimised ones."""
    cloaked = wintypes.DWORD()
    _DwmGet(hwnd, _CLOAKED, ctypes.byref(cloaked), 4)
    return bool(_IsWindow(hwnd) and _IsVisible(hwnd) and not cloaked.value)


def open_windows() -> list[Window]:
    """Open app windows, front-most first."""
    handles: list[int] = []
    _EnumWindows(_ENUM(lambda h, _: handles.append(h) or True), 0)
    found = []
    for h in handles:
        if not _shown(h) or _ExStyle(h, -20) & _TOOL_WINDOW or _string(_Class, h) in _DESKTOP_PARTS:
            continue
        title = _string(_Text, h)
        if not title:
            continue
        pid = _pid(h)
        if pid == os.getpid():
            continue  # Agent X never controls its own popup
        exe = _exe(pid)
        stem = Path(exe).stem
        # Store apps such as Calculator share one host program, so use the title.
        names = (title,) if stem.lower() == "applicationframehost" else (stem, _description(exe))
        found.append(Window(h, pid, title, tuple(n for n in names if n)))
    return found


def app_pickers() -> set[int]:
    """Windows' own "Pick an app" boxes. open_windows() leaves these out, because Windows hides part of them."""
    handles: list[int] = []
    _EnumWindows(_ENUM(lambda h, _: handles.append(h) or True), 0)
    return {h for h in handles if _IsVisible(h) and Path(_exe(_pid(h))).stem.lower() == "openwith"}


def still_there(w: Window) -> bool:
    return bool(_shown(w.hwnd) and _pid(w.hwnd) == w.pid)


def enabled(w: Window) -> bool:
    """False while a window of its own, such as "Save?", must be answered first."""
    return bool(user32.IsWindowEnabled(wintypes.HWND(w.hwnd)))


def is_front(w: Window) -> bool:
    return _Foreground() == w.hwnd


def state(w: Window) -> str:
    return "minimise" if _IsIconic(w.hwnd) else "maximise" if _IsZoomed(w.hwnd) else "restore"


def wait_for(test, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while True:
        if test():
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(0.05)


def bring_to_front(w: Window) -> None:
    if _IsIconic(w.hwnd):
        _ShowAsync(w.hwnd, _SW["restore"])
        wait_for(lambda: not _IsIconic(w.hwnd), 2)
    for _ in range(3):
        # Windows only lets the program that got the latest input change the front window.
        # A mouse movement of zero counts as input and moves nothing.
        _MouseEvent(0x0001, 0, 0, 0, 0)
        _SetForeground(w.hwnd)
        if wait_for(lambda: is_front(w), 0.3):
            return
    _SwitchTo(w.hwnd, True)


def set_state(w: Window, wanted: str) -> None:
    _ShowAsync(w.hwnd, _SW[wanted])


def ask_to_close(w: Window) -> None:
    """The same as clicking X. Never force-closes, so the app can ask about unsaved work."""
    if not _Post(w.hwnd, _WM_CLOSE, 0, 0):
        raise RuntimeError("Windows blocked it. The app may be running as administrator.")
