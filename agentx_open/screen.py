"""Reads and uses any window through Windows' own list of its parts (UI Automation). A picture of the window only for a model that asks for it."""
from __future__ import annotations

import base64
import ctypes
import os
import re
import secrets
import struct
import subprocess
import threading
import time
import uuid
import zlib
from ctypes import wintypes
from dataclasses import replace
from pathlib import Path
from typing import Callable

from agentx import windows
from agentx.windows import Window

from .model import Stopped
from .steps import GOES_ON, Item, Step, View, most_useful, newest_first, replaces, slider_number, without_doubles

_TEXT_WAY = (10014, "Text")
MOST_ITEMS, MOST_TEXT = 80, 1200
MOST_WRITTEN = 3000  # letters of a text that a model gets whole, for "make it shorter"
COMMAND_SECONDS = 60
POWERSHELL = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
_KINDS = {50000: "button", 50002: "switch", 50003: "list", 50004: "box", 50005: "link", 50007: "list item", 50011: "menu item", 50013: "choice", 50015: "slider", 50016: "box",
          50019: "tab", 50024: "tree item", 50029: "cell", 50030: "box", 50031: "button", 50035: "column"}
_TEXT, _DOCUMENT = 50020, 50030
_CHOICES = 50003
_MORE_THAN_TEXT = (50005, 50006, 50036)  # a link, a picture, a table
_NAME, _TYPE, _BOX, _ENABLED, _PASSWORD, _OFFSCREEN, _FOCUS = 30005, 30003, 30001, 30010, 30019, 30022, 30008
_VALUE_IS, _READONLY, _TOGGLE_IS, _SELECTED = 30045, 30046, 30086, 30079
_HAS_TOGGLE, _HAS_SELECT, _HAS_VALUE = 30041, 30036, 30043
_HAS_RANGE, _RANGE_IS, _RANGE_FIXED, _LEAST, _MOST = 30033, 30047, 30048, 30049, 30050  # of a slider
_INVOKE, _SELECT, _EXPAND, _TOGGLE, _SCROLL_TO = (10000, "Invoke"), (10010, "SelectionItem"), (10005, "ExpandCollapse"), (10015, "Toggle"), (10017, "ScrollItem")
_RANGE = (10003, "RangeValue")
_BROWSERS = re.compile(r"chrome|edge|firefox|brave|opera|vivaldi", re.I)
_NO_ANSWER = -2146233083  # Windows' own sign for "it took too long"
PAGE_SECONDS = 8  # how long an empty web page may take to appear
PATIENCE, LESS = 4000, 2000  # milliseconds for a part of a window that doesn't answer. Windows itself waits 20 seconds, at every look
_SCROLL_BAR = re.compile(r"(?:Line|Page|Column) (?:up|down|left|right)")
_TITLE_BUTTONS = re.compile(r"(?:Minimi[sz]e|Maximi[sz]e|Restore)(?: \S+)?", re.I)
user32 = ctypes.WinDLL("user32", use_last_error=True)

KEYS = {"enter": 13, "return": 13, "tab": 9, "esc": 27, "escape": 27, "space": 32, "backspace": 8, "delete": 46, "del": 46, "insert": 45, "home": 36, "end": 35, "pageup": 33, "page up": 33, "pagedown": 34, "page down": 34,
        "left": 37, "up": 38, "right": 39, "down": 40, "ctrl": 17, "control": 17, "alt": 18, "shift": 16, "win": 91, "windows": 91, "plus": 187, "minus": 189, "printscreen": 44, **{f"f{i}": 111 + i for i in range(1, 13)}}
_EXTRA = {33, 34, 35, 36, 37, 38, 39, 40, 45, 46, 91, 44}  # keys that need Windows' "extended" mark


def _tidy(name: str | None) -> str:
    """One line, without the invisible signs that web pages put into names."""
    return " ".join(re.sub(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]", "", name or "").split())


def page_name(name: str, kind: int, names: tuple[str, ...]) -> str:
    """Word shows its page twice: "Document1", and "Page 1 content", which takes no text. Only the first stays, with a name that says what it is."""
    if "winword" not in " ".join(names).lower():
        return name
    return "Document" if kind == _DOCUMENT else "" if re.fullmatch(r"Page \d+ content", name) else name


def page_text(text: str) -> str:
    """Word marks the end of a table cell, a new page and a picture with signs of its own."""
    text = re.sub(r"\x07+", " | ", text.replace("\x0b", "\n").replace("\x0c", "\n").replace("\ufffc", ""))
    return re.sub(r"\r\n?", "\n", text).strip()


def _letters(text: str) -> int:
    return len("".join(text.split()))


def key_codes(text: str) -> list[int]:
    out = []
    for part in re.split(r"\s*\+\s*", text.strip().lower()):
        if part in KEYS:
            out.append(KEYS[part])
        elif len(part) == 1 and part.isalnum() and part.isascii():
            out.append(ord(part.upper()))
        else:
            raise RuntimeError(f"I don't know the key '{part}'")
    return out


class _Key(ctypes.Structure):
    _fields_ = [("vk", ctypes.c_ushort), ("scan", ctypes.c_ushort), ("flags", ctypes.c_uint), ("time", ctypes.c_uint), ("extra", ctypes.c_size_t)]


class _Union(ctypes.Union):
    _fields_ = [("key", _Key), ("room", ctypes.c_byte * 32)]


class _Input(ctypes.Structure):
    _anonymous_, _fields_ = ("u",), [("kind", ctypes.c_uint), ("u", _Union)]


def _send(vk: int, scan: int, flags: int) -> None:
    one = _Input(kind=1)
    one.key = _Key(vk, scan, flags, 0, 0)
    user32.SendInput(1, ctypes.byref(one), ctypes.sizeof(_Input))


def press_keys(codes: list[int]) -> None:
    for vk in codes:
        _send(vk, 0, 1 if vk in _EXTRA else 0)
    for vk in reversed(codes):
        _send(vk, 0, (1 if vk in _EXTRA else 0) | 2)


def here(goal: str) -> bool:
    """Whether the request is about the window that is in front already."""
    return bool(re.search(r"\b(?:this|here|current|active)\b|\bin front\b|\bthe (?:page|window|tab|document|selected|selection)\b", re.sub(r"\bthis (?:laptop|computer|pc|machine|week|month|year|morning|evening)\b", "", goal, flags=re.I), re.I))


class Desktop:
    _written = "", ""  # the box with the most text, and that text
    _slow = _blind = 0  # a window with a part that never answers, and one that can't be drawn
    mark: Callable = staticmethod(lambda spot=None: None)  # shows the person the place of the next click

    def __init__(self, stopped: Callable[[], bool] = lambda: False, aside: Callable[[bool], None] = lambda away: None, goal: str = "", last: int = 0):
        """aside(True) takes Agent X's own window out of the way of a mouse click, aside(False) brings it back."""
        import comtypes.client
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as api
        self._api, self._stopped, self._aside = api, stopped, aside
        self._ui = comtypes.client.CreateObject(api.CUIAutomation8, interface=api.IUIAutomation2)
        self._ui.AutoSetFocus = 0
        self._ask = self._ui.CreateCacheRequest()  # everything about every part in one question: much quicker
        for p in (_NAME, _TYPE, _BOX, _ENABLED, _PASSWORD, _OFFSCREEN, _VALUE_IS, _READONLY, _TOGGLE_IS, _SELECTED, _HAS_TOGGLE, _HAS_SELECT, _HAS_VALUE, _HAS_RANGE, _RANGE_IS, _RANGE_FIXED, _LEAST, _MOST):
            self._ask.AddProperty(p)
        test = self._ui.CreatePropertyCondition(_TYPE, _TEXT)
        for kind in _KINDS:
            test = self._ui.CreateOrCondition(test, self._ui.CreatePropertyCondition(_TYPE, kind))
        self._test = test
        self._window: Window | None = None
        # The window that was already in front has usually nothing to do with the request, and it is the owner's.
        # last: the window of the request before this one, which a request like "close it" is about.
        front = None if here(goal) else self._front()
        self._not_ours = front.hwnd if front and front.hwnd != last else 0
        self._goal = goal
        self._parts: dict[int, object] = {}
        self._page = 0
        self._shown: tuple[int, set] | None = None  # the window and its items at the last look
        self._apps: dict[str, str] | None = None

    @property
    def last(self) -> int:
        return self._window.hwnd if self._window else 0

    # --- looking ---

    def _front(self) -> Window | None:
        """The window in front, not counting Agent X itself."""
        every = [w for w in windows.open_windows() if windows.state(w) != "minimise"]
        # Always-on-top windows come first in Windows' list, even when another one is really being used.
        front = windows._Foreground()
        return next((w for w in every if w.hwnd == front), None) or next((w for w in every if not windows._ExStyle(w.hwnd, -20) & 8), None) or (every[0] if every else None)

    def _roots(self, w: Window) -> list[int]:
        """The window and its open menus, which are small windows of their own."""
        found: list[int] = []

        def one(h, _):
            if h != w.hwnd and windows._IsVisible(h) and windows._shown(h):
                kind = windows._string(windows._Class, h)
                if kind == "#32768" or (windows._pid(h) == w.pid and not windows._string(windows._Text, h) and re.search(r"menu|popup|dropdown", kind, re.I)):
                    found.append(h)
            return True
        windows._EnumWindows(windows._ENUM(one), 0)
        return [*found, w.hwnd]

    def look(self) -> View:
        self._window = self._front()
        if self._window and self._window.hwnd == self._not_ours:
            self._window = None
        others = [w.title[:60] for w in windows.open_windows() if not self._window or w.hwnd != self._window.hwnd][:12]
        if not self._window:
            return View("", "", [], [], others)
        before, now, ready, woken, end = None, None, 0.0, 0.0, time.monotonic() + PAGE_SECONDS
        slow, web = False, bool(_BROWSERS.search(" ".join(self._window.names))) and not re.match(r"about:blank|new (?:tab|inprivate|incognito)", self._window.title, re.I)
        while True:  # until two looks in a row agree
            began = time.monotonic()
            try:
                now = self._read(self._window)
            except Exception:  # still changing
                now = None
            slow = time.monotonic() - began > LESS / 1000
            names = now and [(i.name, i.kind) for i in now[0]]
            # Only the browser's own buttons so far. The page's search box comes seconds later, and a model would take the address bar.
            loading = web and now and (not self._page or time.monotonic() < woken) and time.monotonic() < end and not self._stopped()
            if names is not None and (names == before or slow) and not loading:  # slow: a second look would take as long again
                break
            if loading and not self._page:
                self._wake(self._window)
                woken = time.monotonic() + 2  # a woken page fills up in pieces
            if not loading:
                ready = ready or time.monotonic()
                if time.monotonic() - ready > 2.5 or self._stopped():  # something on it keeps changing
                    break
            before = names
            time.sleep(0.4 if web else 0.2)  # a page is built up in pieces
        items, texts, parts = now or ([], [], {})
        kept = without_doubles([(i.name, i.kind) for i in items])
        if "winword" in " ".join(self._window.names).lower():
            kept.sort(key=lambda n: (items[n].name, items[n].kind) != ("Document", "box"))  # the page first: small models take the first box that they see
        parts = {k + 1: parts[n + 1] for k, n in enumerate(kept)}
        items = every = [replace(items[n], number=k + 1) for k, n in enumerate(kept)]
        same = self._shown and self._shown[0] == self._window.hwnd
        items, new = newest_first(items, self._shown[1] if same else set())
        shown = most_useful(items, MOST_ITEMS)
        if new:  # the numbers changed, so find each part by its old place
            first = [n for n, i in enumerate(every) if (i.name, i.kind) not in self._shown[1]]
            order = first + [n for n in range(len(every)) if n not in set(first)]
            parts = {k + 1: parts[n + 1] for k, n in enumerate(order)}
        self._shown = self._window.hwnd, {(i.name, i.kind) for i in items}
        self._parts = parts
        title = windows._string(windows._Text, self._window.hwnd) or self._window.title  # a page gets its title only when it is loaded
        return View(title[:120], self._window.names[-1] if self._window.names else "", shown, texts, others, len(items) - len(shown), new, self._written, self._picture(self._window.hwnd), bool(web and now and not self._page))

    def _picture(self, hwnd: int) -> bytes:
        """The tiny picture, but never waiting for a window that doesn't answer."""
        got: list[bytes] = []
        if hwnd != self._blind:
            one = threading.Thread(target=lambda: got.append(picture(hwnd)), daemon=True)
            one.start()
            one.join(2)
            if one.is_alive():
                self._blind = hwnd
        return got[0] if got else b""

    def _wake(self, w: Window) -> None:
        """Ask Windows what is in the middle of the page. A page that was loaded behind another window stays unreadable until someone asks this. It clicks nothing."""
        r = wintypes.RECT()
        windows.user32.GetWindowRect(wintypes.HWND(w.hwnd), ctypes.byref(r))
        wide, high = r.right - r.left, r.bottom - r.top
        for x, y in ((2, 2), (1, 2), (3, 2), (2, 3)):  # quarters: Agent X itself may be in front of one of them
            x, y = r.left + wide * x // 4, r.top + high * y // 4
            if _window_at(x, y) == w.hwnd:
                try:
                    self._ui.ElementFromPoint(self._api.tagPOINT(x, y))
                except Exception:  # the page is just changing
                    pass
                return

    def _read(self, w: Window) -> tuple[list[Item], list[str], dict[int, object]]:
        """What is in the window. Only here the waiting is cut short: a click may really need longer."""
        usual, began = self._ui.TransactionTimeout, time.monotonic()
        self._ui.TransactionTimeout = LESS if self._slow == w.hwnd else PATIENCE
        try:
            return self._read_all(w)
        except Exception:
            self._slow = 0  # perhaps it only needed longer
            raise
        finally:
            self._ui.TransactionTimeout = usual
            if time.monotonic() - began >= PATIENCE / 1000:
                self._slow = w.hwnd

    def _read_all(self, w: Window) -> tuple[list[Item], list[str], dict[int, object]]:
        items, texts, parts, seen, room = [], [], {}, set(), MOST_TEXT
        self._written = "", ""
        choices: set[str] = set()  # names of the boxes with choices
        pages, self._page = [], 0  # where a web page is shown, and how many things with a name are on it
        for root in self._roots(w):
            found = self._ui.ElementFromHandle(root).FindAllBuildCache(4, self._test, self._ask)
            edge, row = wintypes.RECT(), None
            windows.user32.GetWindowRect(root, ctypes.byref(edge))
            for i in range(found.Length):
                p = found.GetElement(i)
                get = p.GetCachedPropertyValue
                name, type_ = _tidy(get(_NAME)), get(_TYPE)
                box = p.CachedBoundingRectangle
                if get(_OFFSCREEN) or box.right <= box.left or box.bottom <= box.top:
                    continue
                if type_ == _DOCUMENT:
                    pages.append(box)
                elif name and any(q.left <= box.left and q.top <= box.top and box.right <= q.right + 2 and box.top < q.bottom for q in pages):
                    self._page += 1
                if edge.right > edge.left and (box.right <= edge.left or box.left >= edge.right or box.bottom <= edge.top or box.top >= edge.bottom):
                    continue  # scrolled away. Some apps, such as Telegram, don't say so themselves
                if type_ == _TEXT:
                    if name and name not in seen and room > 0:
                        seen.add(name)
                        texts.append(name[:room])
                        room -= len(name)
                    continue
                kind, about, adds = _KINDS[type_], "", False
                if not get(_ENABLED) or get(_PASSWORD) or (type_ == 50000 and (_TITLE_BUTTONS.fullmatch(name) or _SCROLL_BAR.fullmatch(name))) or (type_ == 50011 and name == "System"):
                    continue
                if kind == "list" and get(_HAS_VALUE) and not get(_READONLY):
                    kind = "box"  # a box with suggestions, such as the search on a website
                if kind == "box" and type_ != _DOCUMENT and get(_HAS_VALUE) and get(_READONLY):  # only shows something, such as a file's size
                    value = _tidy(str(get(_VALUE_IS) or ""))
                    if value and room > 0 and value not in seen:
                        seen.add(value)
                        texts.append(f"{name}: {value}"[:room] if name else value[:room])
                        room -= len(texts[-1])
                    continue
                if kind == "box":
                    if name and not (name := page_name(name, type_, w.names)):
                        continue
                    name = name or "text box"
                    if type_ == _DOCUMENT and get(_HAS_VALUE) and get(_READONLY):
                        continue  # a page to read, not to write in: its texts are listed by themselves
                    held = str(get(_VALUE_IS) or "") if get(_HAS_VALUE) else ""
                    if name == "Document" and type_ == _DOCUMENT:
                        held, adds = self._page_text(p)
                    about = " ".join(held.split())[:80]
                    if len(self._written[1]) < len(held) <= MOST_WRITTEN + len(GOES_ON) and about != name and not re.search(r"search|address|url|filter", name, re.I):
                        self._written = name[:90], re.sub(r"\r\n?", "\n", held).strip()
                    if about == name:
                        about = ""
                elif kind == "slider":
                    about = f"{get(_RANGE_IS):.6g} ({get(_LEAST):.6g} to {get(_MOST):.6g})" if get(_HAS_RANGE) and not get(_RANGE_FIXED) else ""
                elif get(_HAS_TOGGLE):
                    kind, about = "switch", {0: "off", 1: "on"}.get(get(_TOGGLE_IS), "")
                elif get(_HAS_SELECT) and get(_SELECTED):
                    about = "chosen"
                if kind == "list item":
                    row = box
                elif kind == "cell" and row and row.left <= box.left and box.right <= row.right and row.top <= box.top and box.bottom <= row.bottom:
                    if name and name not in seen and room > 0:  # a piece of the row above it: only its words are new
                        seen.add(name)
                        texts.append(name[:room])
                        room -= len(name)
                    continue
                key = (name, kind, box.left, box.top)
                if not name or key in seen:
                    continue
                seen.add(key)
                number = len(items) + 1
                if kind == "box" and type_ == _CHOICES:
                    choices.add(name)
                items.append(Item(number, name[:90], kind, about, adds, kind == "box" and name in choices))  # the box inside it has the same name
                parts[number] = p
        shown = {i.name for i in items}
        return items, [t for t in texts if t not in shown], parts

    def _page_text(self, p) -> tuple[str, bool]:
        """The text on Word's page. True: it must not be replaced, because a part of it would be lost: it is long, or it has tables, pictures or links."""
        try:
            text = self._way(p, _TEXT_WAY).DocumentRange.GetText(MOST_WRITTEN + 1)
        except Exception:
            return "", True  # unknown, so nothing is replaced
        long, text = len(text) > MOST_WRITTEN, page_text(text[:MOST_WRITTEN])
        if long:
            return text + GOES_ON, True
        if not text:
            return "", False
        test = None
        for kind in _MORE_THAN_TEXT:
            one = self._ui.CreatePropertyCondition(_TYPE, kind)
            test = self._ui.CreateOrCondition(test, one) if test else one
        try:
            return text, bool(p.FindFirst(4, test))
        except Exception:
            return text, True

    # --- doing ---

    def use(self, step: Step, item: Item | None) -> str:
        return getattr(self, f"_do_{step.do}")(step, item) or ""

    def _to_front(self) -> Window:
        w = self._window
        if not w or not windows.still_there(w):
            raise RuntimeError("that window isn't open any more")
        if covered():  # the window may still count as the one in front, but no key would reach it
            raise RuntimeError(COVERED)
        if not windows.is_front(w):
            windows.bring_to_front(w)
            if not windows.wait_for(lambda: windows.is_front(w), 1):
                raise RuntimeError("the window didn't come to the front" if windows._Foreground() else COVERED)
        return w

    def _part(self, item: Item):
        """The part that was approved, if it is still the same."""
        p = self._parts.get(item.number)
        try:
            same = p is not None and item.name in ((real := _tidy(p.CurrentName)[:90] or "text box"), page_name(real, p.CurrentControlType, self._window.names if self._window else ())) and p.CurrentIsEnabled
        except Exception:
            same = False
        if not same:
            raise RuntimeError(f"'{item.name}' isn't there any more")
        return p

    def _dialog(self) -> bool:
        """A window that belongs to another one, such as Find and Replace."""
        return bool(self._window and user32.GetWindow(wintypes.HWND(self._window.hwnd), 4))

    def _without_waiting(self, press: Callable[[], None]) -> None:
        """A program that opens a message answers only when the message is closed. The button was pressed all the same."""
        usual = self._ui.TransactionTimeout
        self._ui.TransactionTimeout = PATIENCE
        try:
            press()
        except Exception as e:
            if getattr(e, "hresult", 0) != _NO_ANSWER:
                raise
        finally:
            self._ui.TransactionTimeout = usual

    def _way(self, p, way):
        found = p.GetCurrentPattern(way[0])
        return found.QueryInterface(getattr(self._api, f"IUIAutomation{way[1]}Pattern")) if found else None

    def _mouse(self, p, button: str = "left", times: int = 1) -> None:
        self._to_front()
        self._aside(True)
        try:
            time.sleep(0.1)
            self._click(p, button, times)
        finally:
            self._aside(False)

    def _ours(self, top: int) -> bool:
        """Whether this is the window that the step was approved for, or a menu or dialog of the same program."""
        w = self._window
        return bool(w and top and windows._pid(top) != os.getpid() and (top == w.hwnd or windows._pid(top) == windows._pid(w.hwnd)))

    def at(self, spot: tuple[float, float], items: list[Item]) -> Item | None:
        """The item of the list at this place of the picture: the smallest one, as a button can be inside a row. A big one, such as a whole page, is only what lies behind."""
        where, r = self._place(spot), wintypes.RECT()
        if not where:
            return None
        windows.user32.GetWindowRect(wintypes.HWND(self._window.hwnd), ctypes.byref(r))
        big = (r.right - r.left) * (r.bottom - r.top) / 12
        found = []
        for i in items:
            try:
                b = self._parts[i.number].CachedBoundingRectangle
            except Exception:
                continue
            if b.left <= where[0] < b.right and b.top <= where[1] < b.bottom:
                found.append(((b.right - b.left) * (b.bottom - b.top), i.number, i))
        return min(found)[2] if found and min(found)[0] < big else None

    def _place(self, share: tuple[float, float] | None) -> tuple[int, int] | None:
        """A place of the picture on the screen."""
        r = wintypes.RECT()
        if not share or not self._window or not windows.user32.GetWindowRect(wintypes.HWND(self._window.hwnd), ctypes.byref(r)):
            return None
        return min(r.left + round((r.right - r.left) * share[0]), r.right - 1), min(r.top + round((r.bottom - r.top) * share[1]), r.bottom - 1)

    def shot(self, items: list[Item]) -> bytes:
        """The window as a picture for the model, with the numbers of the list on it. It is never saved. Other windows are never on it."""
        marks = []
        for i in items:
            try:
                b = self._parts[i.number].CachedBoundingRectangle
                marks.append((i.number, b.left, b.top))
            except Exception:
                pass
        return self._photo(marks)

    def _photo(self, marks, around: tuple[float, float] | None = None) -> bytes:
        if not self._window or self._window.hwnd == self._blind:
            return b""
        got: list[bytes] = []
        one = threading.Thread(target=lambda: got.append(photo(self._window.hwnd, marks, around)), daemon=True)
        one.start()
        one.join(5)
        return got[0] if got else b""

    def piece(self, spot: tuple[float, float]) -> bytes:
        """The part of the window around this place, to check it before a click."""
        return self._photo((), spot)

    def _do_point(self, step, item):
        self._to_front()
        if not (where := self._place(step.spot)):
            raise RuntimeError("that place isn't known")
        self._aside(True)
        try:
            time.sleep(0.1)
            self._hit(*where, "left", 1)
        finally:
            self._aside(False)
        time.sleep(0.7)

    def aim(self, step: Step | None = None, item: Item | None = None) -> None:
        """Show the person where this step is going to click or type, before it does. Without a step: nowhere."""
        spot = None
        try:
            if step and step.do == "point":
                spot = self._place(step.spot)
            elif step and item and step.do in ("press", "double_press", "right_press", "type"):
                b = self._parts[item.number].CachedBoundingRectangle
                spot = ((b.left + b.right) // 2, (b.top + b.bottom) // 2) if b.right > b.left else None
            self.mark(spot if spot and self._ours(_window_at(*spot)) else None)
        except Exception:
            pass  # only decoration

    def _click(self, p, button: str, times: int) -> None:
        if way := self._way(p, _SCROLL_TO):
            try:
                way.ScrollIntoView()
                time.sleep(0.2)
            except Exception:
                pass
        box = p.CurrentBoundingRectangle
        x, y = (box.left + box.right) // 2, (box.top + box.bottom) // 2
        if box.right <= box.left:
            raise RuntimeError("something covers that place")
        self._hit(x, y, button, times)

    def _hit(self, x: int, y: int, button: str, times: int) -> None:
        if not self._ours(_window_at(x, y)):
            raise RuntimeError("something covers that place")  # it never clicks another window, above all not Agent X's own
        user32.SetCursorPos(x, y)
        time.sleep(0.1)
        down, up = (2, 4) if button == "left" else (8, 16)
        for _ in range(times):
            user32.mouse_event(down, 0, 0, 0, 0)
            user32.mouse_event(up, 0, 0, 0, 0)
            time.sleep(0.05)

    def _do_press(self, step, item):
        p = self._part(item)
        ways = [(_TOGGLE, "Toggle"), (_INVOKE, "Invoke"), (_SELECT, "Select"), (_EXPAND, "Expand")]
        row = item.kind in ("list item", "tree item", "cell")
        # A real click selects a file but opens a chat. Windows' own "Select" and "Invoke" do only one of them.
        # And when a button of a dialog opens a message, "Invoke" waits until the message is closed, and nobody can read it until then.
        if row or item.kind == "button" and self._dialog():
            try:
                self._mouse(p)
                time.sleep(0.7)
                return
            except Stopped:
                raise
            except Exception:  # covered or partly scrolled away
                if row:
                    ways[1], ways[2] = ways[2], ways[1]
        for way, act in ways:
            if item.kind == "switch" and way is not _TOGGLE:
                continue
            if found := self._way(p, way):
                if way is _EXPAND and found.CurrentExpandCollapseState == 1:
                    found.Collapse()
                else:
                    self._without_waiting(getattr(found, act))
                break
        else:
            self._mouse(p)
        time.sleep(0.7)

    def _do_double_press(self, step, item):
        self._mouse(self._part(item), times=2)
        time.sleep(1)

    def _do_right_press(self, step, item):
        self._mouse(self._part(item), "right")
        time.sleep(0.7)

    def _do_type(self, step, item):
        if item.kind == "slider":
            return self._set(self._part(item), slider_number(step.text))
        w, p = self._to_front(), self._part(item)
        if p.CurrentIsPassword:
            raise RuntimeError("that is a password box")
        p.SetFocus()
        time.sleep(0.2)
        if not p.CurrentHasKeyboardFocus or not self._keyboard_in(w, p):  # in some apps, choosing the box brings another window to the front
            self._mouse(p)
            time.sleep(0.2)
        self._no_password()
        word = item.name == "Document" and p.CurrentControlType == _DOCUMENT
        if word and not item.adds and self._page_text(p)[1]:
            raise RuntimeError("the text on the page is longer now, or it has tables, pictures or links, so nothing was replaced")
        old = self._value(p) if replaces(item) else ""
        if replaces(item):
            self._select_all(p)  # so the new text takes the place of the old
        for i, letter in enumerate(step.text.replace("\r\n", "\n")):
            if i % 10 == 0 and (self._stopped() or not self._keyboard_in(w, p)):
                if self._stopped():
                    raise Stopped
                raise RuntimeError(f"another window came in front while typing{who()}")
            if letter == "\n":
                press_keys([13])
            else:
                raw = letter.encode("utf-16-le")
                for j in range(0, len(raw), 2):
                    unit = int.from_bytes(raw[j:j + 2], "little")
                    _send(0, unit, 4), _send(0, unit, 6)
            time.sleep(0.012)
        time.sleep(0.4)
        now = self._value(p)
        if old and _letters(now) >= _letters(old) + _letters(step.text) * 0.9:
            raise RuntimeError("the old text is still there too")
        return typed_note(now)

    def _keyboard_in(self, w: Window, p) -> bool:
        """Whether typing reaches the approved window. A page inside an app can have a window of its own, which Windows then calls the front one: there it must be exactly the approved box."""
        if windows.is_front(w):
            return True
        try:
            return bool(self._ui.CompareElements(self._ui.GetFocusedElement(), p))
        except Exception:
            return False

    def _select_all(self, p) -> None:
        for keys in (["ctrl+a"], ["ctrl+home", "ctrl+shift+end"]):  # some older boxes don't know Ctrl+A
            for k in keys:
                press_keys(key_codes(k))
            time.sleep(0.1)
            sure = self._selected(p)
            if sure:
                return
        if sure is False:
            raise RuntimeError("the old text can't be selected, so nothing was typed")

    def _selected(self, p) -> bool | None:
        """Whether all of the box's text is selected. None: the box doesn't tell."""
        try:
            chosen = self._way(p, _TEXT_WAY).GetSelection()
            chosen = "".join(chosen.GetElement(n).GetText(-1) for n in range(chosen.Length))
        except Exception:
            return None
        whole = _letters(self._value(p))
        return None if not whole else _letters(chosen) >= whole * 0.9

    def _set(self, p, wanted: float) -> None:
        found = self._way(p, _RANGE)
        if not found or found.CurrentIsReadOnly:
            raise RuntimeError("this slider can't be set")
        least, most = found.CurrentMinimum, found.CurrentMaximum
        if not least <= wanted <= most:
            raise RuntimeError(f"this slider goes from {least:.6g} to {most:.6g}")
        found.SetValue(wanted)
        time.sleep(0.7)
        if abs(found.CurrentValue - wanted) > max((most - least) / 50, found.CurrentSmallChange or 0):
            raise RuntimeError(f"the slider is at {found.CurrentValue:.6g} now, not at {wanted:.6g}")

    def _value(self, p) -> str:
        try:
            if value := str(p.GetCurrentPropertyValue(_VALUE_IS) or ""):
                return value
            return page_text(self._way(p, _TEXT_WAY).DocumentRange.GetText(MOST_WRITTEN * 2)) if p.CurrentControlType == _DOCUMENT else ""
        except Exception:
            return ""

    def _no_password(self) -> None:
        try:
            secret = self._ui.GetFocusedElement().CurrentIsPassword
        except Exception:
            secret = False
        if secret:
            raise RuntimeError("the keyboard is in a password box")

    def _do_key(self, step, item):
        codes = key_codes(step.text)
        if 91 not in codes:  # with the Windows key it doesn't matter which window is in front
            if not self._window:
                raise RuntimeError("no app is open for this yet")
            self._to_front()
        self._no_password()
        w = self._window
        press_keys(codes)
        time.sleep(1)
        if sorted(codes) == [18, 115] and windows.still_there(w):  # Alt+F4. The new Notepad doesn't listen to it
            if windows.enabled(w):  # otherwise it asks something in a window of its own, such as "Save?"
                windows.ask_to_close(w)
            if not windows.wait_for(lambda: not windows.still_there(w), 2):
                raise RuntimeError("the window is still open. It may be asking something first")

    def _do_scroll(self, step, item):
        self._to_front()
        press_keys([34 if "down" in step.text.lower() else 33])
        time.sleep(0.5)

    def _do_wait(self, step, item):
        m = re.search(r"\d+", step.text)
        end = time.monotonic() + min(int(m[0]) if m else 2, 30)
        while time.monotonic() < end:
            if self._stopped():
                raise Stopped
            time.sleep(0.1)

    def _do_window(self, step, item):
        wanted = step.text.lower().strip()
        every = windows.open_windows()
        found = next((w for w in every if w.title.lower() == wanted), None) or next((w for w in every if wanted in w.title.lower() or any(wanted in n.lower() for n in w.names)), None)
        if not found:
            raise RuntimeError("no open window has that title")
        self._not_ours = 0  # the person said yes to using it
        windows.bring_to_front(found)
        time.sleep(0.5)

    def apps(self) -> dict[str, str]:
        if self._apps is None:
            from comtypes.client import CreateObject
            every = CreateObject("Shell.Application", dynamic=True).NameSpace("shell:AppsFolder").Items()
            pairs = [(every.Item(i).Name, every.Item(i).Path) for i in range(every.Count)]
            self._apps = {n: p for n, p in pairs if n and p}
        return self._apps

    def _do_open(self, step, item):
        kind, target = where(step.text, self.apps())
        if kind == "app" and not _ANOTHER.search(f"{self._goal} {step.text}") and (ready := open_already(step.text, windows.open_windows())):
            if ready.hwnd == self._not_ours:
                self._not_ours = 0
            windows.bring_to_front(ready)
            time.sleep(0.4)
            return "It was open already, so its window is in front now. No second one was opened."
        before = {w.hwnd: w.title for w in windows.open_windows()}
        if kind == "app":
            subprocess.Popen(["explorer.exe", rf"shell:AppsFolder\{target}"])
        else:
            os.startfile(target)
        # A new window, or one that was there already and now shows something else (a new tab in the browser).
        new = lambda: [w for w in windows.open_windows() if w.hwnd not in before]
        front = self._front()
        moved = lambda: (now := self._front()) and (now.hwnd != (front.hwnd if front else 0) or now.title != before.get(now.hwnd))
        name = _plain(Path(target).name if kind == "path" and os.path.isabs(target) else step.text)
        there = lambda: [w for w in windows.open_windows() if name and any(f" {name} " in f" {_plain(n)} " for n in (w.title, *w.names))]
        if target.startswith("ms-settings:"):  # an open Settings window shows the new page without a new title
            there = lambda: [w for w in windows.open_windows() if w.title == "Settings"]
        windows.wait_for(lambda: self._stopped() or new() or moved(), 3 if there() else 10)
        time.sleep(1.2)
        opened = new() or ([self._front()] if moved() else []) or there()  # the last: it was open already, behind other windows
        if not opened:
            return "it was asked to open, but no new window appeared yet"
        if opened[0].hwnd == self._not_ours:
            self._not_ours = 0
        if not windows.is_front(opened[0]):
            windows.bring_to_front(opened[0])
        time.sleep(0.3)

    def _do_command(self, step, item):
        return run_command(step.text, self._stopped)


SITES = {"youtube": "https://www.youtube.com", "google": "https://www.google.com", "gmail": "https://mail.google.com", "github": "https://github.com", "wikipedia": "https://www.wikipedia.org", "instagram": "https://www.instagram.com",
         "facebook": "https://www.facebook.com", "linkedin": "https://www.linkedin.com", "amazon": "https://www.amazon.in", "flipkart": "https://www.flipkart.com", "reddit": "https://www.reddit.com", "netflix": "https://www.netflix.com"}
for _line in (Path(windows.__file__).with_name("sites.txt")).read_text("utf-8").splitlines():
    if _line and _line[0] != "#":
        SITES.update(dict.fromkeys(_line.split(" = ")[0].split(", "), _line.split(" = ")[1]))
_WEB = re.compile(r"(?:https?://)?(?:[a-z0-9-]+\.)+[a-z]{2,}(?::\d+)?(?:[/?#]\S*)?", re.I)
_plain = lambda name: re.sub(r"[^\w+#]+", " ", name.lower()).strip()


_ANOTHER = re.compile(r"\b(?:new|another|second|one more|extra|separate|private|incognito)\b", re.I)


def open_already(text: str, every: list[Window]) -> Window | None:
    """The open window of this app. Only the app's own name counts: a web page about painting isn't Paint."""
    name = _plain(re.sub(r"^(?:open|launch|start|go to)\s+", "", text.strip(), flags=re.I))
    fits = lambda w: name in [_plain(n) for n in w.names] or _plain(w.title) == name or re.search(rf" [-–—] {re.escape(name)}$", " ".join(re.sub(r"[\u200b-\u200f]", "", w.title).lower().split()))
    return next((w for w in every if name and fits(w)), None)


COVERED = "the screen saver or the lock screen is on, so nothing can be clicked or typed"


def covered() -> bool:
    """Whether the screen saver or the lock screen gets the keyboard now. They have a "desktop" of their own in Windows."""
    user, name = ctypes.WinDLL("user32"), ctypes.create_unicode_buffer(100)
    user.OpenInputDesktop.restype = ctypes.c_void_p
    desktop = user.OpenInputDesktop(0, False, 1)
    if not desktop:
        return True
    known = user.GetUserObjectInformationW(ctypes.c_void_p(desktop), 2, name, ctypes.sizeof(name), None)
    user.CloseDesktop(ctypes.c_void_p(desktop))
    return bool(known) and name.value.lower() != "default"


def _window_at(x: int, y: int) -> int:
    """The whole window at this place of the screen."""
    user32.WindowFromPoint.argtypes, user32.WindowFromPoint.restype = [wintypes.POINT], wintypes.HWND
    under = user32.WindowFromPoint(wintypes.POINT(x, y))
    return (user32.GetAncestor(wintypes.HWND(under), 2) or 0) if under else 0


def who() -> str:
    """The program in front, for the report. Never the title, which may be private."""
    front = windows._Foreground()
    program = Path(windows._exe(windows._pid(front))).stem if front else ""
    return f" ({program})" if program else ""


def typed_note(value: str) -> str:
    """Some apps, such as Telegram, keep the text of a box to themselves. Without this note a model types it again."""
    return "" if value.strip() else "The text was typed. This app doesn't show what is in the box, so don't type it again."


def picture(hwnd: int, wide: int = 96, high: int = 60) -> bytes:
    """The window, shrunk to a few grey dots. It is only compared with the next one, and never saved, shown or sent."""
    r = wintypes.RECT()
    user, gdi = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
    for f in (user.GetDC, gdi.CreateCompatibleDC, gdi.CreateCompatibleBitmap, gdi.SelectObject):
        f.restype = ctypes.c_void_p
    if not user.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(r)) or r.right <= r.left or r.bottom <= r.top:
        return b""
    w, h = r.right - r.left, r.bottom - r.top
    screen = ctypes.c_void_p(user.GetDC(None))
    big, small = ctypes.c_void_p(gdi.CreateCompatibleDC(screen)), ctypes.c_void_p(gdi.CreateCompatibleDC(screen))
    one, two = ctypes.c_void_p(gdi.CreateCompatibleBitmap(screen, w, h)), ctypes.c_void_p(gdi.CreateCompatibleBitmap(screen, wide, high))
    old = ctypes.c_void_p(gdi.SelectObject(big, one)), ctypes.c_void_p(gdi.SelectObject(small, two))
    try:
        if not user.PrintWindow(wintypes.HWND(hwnd), big, 2):  # 2: also what the graphics card draws
            return b""
        gdi.SetStretchBltMode(small, 4)
        gdi.StretchBlt(small, 0, 0, wide, high, big, 0, 0, w, h, 0x00CC0020)
        head = (ctypes.c_uint32 * 10)(40, wide, high, 1 | 32 << 16)
        dots = ctypes.create_string_buffer(wide * high * 4)
        gdi.SelectObject(small, old[1])
        return bytes((dots.raw[i] + dots.raw[i + 1] + dots.raw[i + 2]) // 3 for i in range(0, len(dots), 4)) if gdi.GetDIBits(small, two, 0, high, dots, ctypes.byref(head), 0) else b""
    finally:
        gdi.SelectObject(big, old[0])
        gdi.DeleteObject(one), gdi.DeleteObject(two), gdi.DeleteDC(big), gdi.DeleteDC(small), user.ReleaseDC(None, screen)


def photo(hwnd: int, marks: list[tuple[int, int, int]] = (), around: tuple[float, float] | None = None, most: int = 1280) -> bytes:
    """The window as a picture, at most this many dots wide or high. marks: (number, left, top) on the screen. around: only a square piece with this place in its middle."""
    r = wintypes.RECT()
    user, gdi = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
    for f in (user.GetDC, gdi.CreateCompatibleDC, gdi.CreateCompatibleBitmap, gdi.SelectObject, gdi.CreateFontW, gdi.CreateSolidBrush):
        f.restype = ctypes.c_void_p
    if not user.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(r)) or r.right <= r.left or r.bottom <= r.top:
        return b""
    w, h = r.right - r.left, r.bottom - r.top
    share = min(1.0, most / max(w, h))
    wide, high = max(1, round(w * share)), max(1, round(h * share))
    side = max(120, min(w, h) // 4) if around else 0
    if around:
        wide = high = 256
    screen = ctypes.c_void_p(user.GetDC(None))
    big, small = ctypes.c_void_p(gdi.CreateCompatibleDC(screen)), ctypes.c_void_p(gdi.CreateCompatibleDC(screen))
    one, two = ctypes.c_void_p(gdi.CreateCompatibleBitmap(screen, w, h)), ctypes.c_void_p(gdi.CreateCompatibleBitmap(screen, wide, high))
    font, black = ctypes.c_void_p(gdi.CreateFontW(-13, 0, 0, 0, 700, 0, 0, 0, 0, 0, 0, 0, 0, "Arial")), ctypes.c_void_p(gdi.CreateSolidBrush(0))
    old = ctypes.c_void_p(gdi.SelectObject(big, one)), ctypes.c_void_p(gdi.SelectObject(small, two))
    old_font = ctypes.c_void_p(gdi.SelectObject(small, font))
    try:
        if not user.PrintWindow(wintypes.HWND(hwnd), big, 2):  # 2: also what the graphics card draws
            return b""
        gdi.SetStretchBltMode(small, 4)
        if around:
            gdi.StretchBlt(small, 0, 0, wide, high, big, round(w * around[0]) - side // 2, round(h * around[1]) - side // 2, side, side, 0x00CC0020)
        else:
            gdi.StretchBlt(small, 0, 0, wide, high, big, 0, 0, w, h, 0x00CC0020)
        gdi.SetTextColor(small, 0x0000FFFF), gdi.SetBkMode(small, 1)  # yellow on black
        for number, left, top in marks:
            x, y, text = round((left - r.left) * share), round((top - r.top) * share), str(number)
            x, y = max(0, min(x, wide - 9 * len(text))), max(0, min(y, high - 14))
            plate = wintypes.RECT(x, y, x + 8 * len(text) + 3, y + 14)
            user.FillRect(small, ctypes.byref(plate), black)
            gdi.TextOutW(small, x + 1, y, text, len(text))
        head = (ctypes.c_uint32 * 10)(40, wide, 2**32 - high, 1 | 32 << 16)  # minus: the first row is the top one
        dots = ctypes.create_string_buffer(wide * high * 4)
        gdi.SelectObject(small, old[1])
        if not gdi.GetDIBits(small, two, 0, high, dots, ctypes.byref(head), 0):
            return b""
        picture = _png(wide, high, dots.raw)
        return picture if len(picture) < BIG else _jpeg(wide, high, dots) or picture  # a page with photos
    finally:
        gdi.SelectObject(small, old_font), gdi.SelectObject(big, old[0])
        gdi.DeleteObject(one), gdi.DeleteObject(two), gdi.DeleteObject(font), gdi.DeleteObject(black), gdi.DeleteDC(big), gdi.DeleteDC(small), user.ReleaseDC(None, screen)


BIG = 200_000  # bytes. A bigger picture is made smaller, because sending and reading it takes the model longer


def _jpeg(wide: int, high: int, dots, quality: int = 75) -> bytes:
    """The same dots as a much smaller JPEG, made by Windows itself. Empty if that didn't work."""
    plus, ole, k = ctypes.WinDLL("gdiplus"), ctypes.WinDLL("ole32"), ctypes.WinDLL("kernel32")
    k.GlobalLock.restype, k.GlobalLock.argtypes, k.GlobalUnlock.argtypes = ctypes.c_void_p, [ctypes.c_void_p], [ctypes.c_void_p]
    guid = lambda text: (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)
    token, image, stream, block = ctypes.c_size_t(), ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()

    class Setting(ctypes.Structure):
        _fields_ = [("count", ctypes.c_size_t), ("what", ctypes.c_ubyte * 16), ("many", ctypes.c_uint32), ("kind", ctypes.c_uint32), ("value", ctypes.c_void_p)]
    number = ctypes.c_uint32(quality)
    setting = Setting(1, guid("1d5be4b5-fa4a-452d-9cdd-5db35105e7eb"), 1, 4, ctypes.addressof(number))
    if plus.GdiplusStartup(ctypes.byref(token), (ctypes.c_uint64 * 3)(1), None):
        return b""
    try:
        if plus.GdipCreateBitmapFromScan0(wide, high, wide * 4, 0x22009, dots, ctypes.byref(image)) or ole.CreateStreamOnHGlobal(None, True, ctypes.byref(stream)):
            return b""
        if plus.GdipSaveImageToStream(image, stream, guid("557cf401-1a04-11d3-9a73-0000f81ef32e"), ctypes.byref(setting)):
            return b""
        size = ctypes.c_uint64()
        ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_int64, ctypes.c_uint32, ctypes.c_void_p)(5, "Seek")(stream, 0, 1, ctypes.byref(size))  # where the writing ended
        if ole.GetHGlobalFromStream(stream, ctypes.byref(block)) or not (start := k.GlobalLock(block)):
            return b""
        try:
            return ctypes.string_at(start, size.value)
        finally:
            k.GlobalUnlock(block)
    finally:
        if stream:
            ctypes.WINFUNCTYPE(ctypes.c_ulong)(2, "Release")(stream)
        if image:
            plus.GdipDisposeImage(image)
        plus.GdiplusShutdown(token)


def _png(wide: int, high: int, dots: bytes) -> bytes:
    """dots: blue, green, red and an unused byte for every dot, the top row first."""
    rgb = bytearray(wide * high * 3)
    rgb[0::3], rgb[1::3], rgb[2::3] = dots[2::4], dots[1::4], dots[0::4]
    rows = b"".join(b"\0" + rgb[y * wide * 3:(y + 1) * wide * 3] for y in range(high))
    part = lambda kind, data: struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", wide, high, 8, 2, 0, 0, 0)) + part(b"IDAT", zlib.compress(rows, 6)) + part(b"IEND", b"")


def exact(text: str, apps: dict[str, str]) -> bool:
    """Whether this is simply the name of an app or a website."""
    return _plain(text) in {_plain(n) for n in apps} or _plain(text) in SITES


def where(text: str, apps: dict[str, str]) -> tuple[str, str]:
    """("app", its Windows id) or ("path", a file, folder or web address)"""
    text = re.sub(r"^(?:\$HOME|\$env:USERPROFILE|~)(?=[\\/]|$)", lambda m: str(Path.home()), text.strip().strip("\"'"), flags=re.I)  # as PowerShell writes it
    text = re.sub(r"^(?:open|launch|start|go to)\s+", "", os.path.expandvars(text), flags=re.I)
    name = _plain(text)
    if found := next((i for n, i in apps.items() if _plain(n) == name), None):
        return "app", found
    if name in SITES:
        return "path", SITES[name]
    if os.path.isabs(text):
        if os.path.exists(text):
            return "path", text
        raise RuntimeError("there is no such file or folder")
    if re.fullmatch(r"ms-settings:[\w-]*", text):
        return "path", text
    if _WEB.fullmatch(text) and not re.search(r"\.(?:exe|txt|docx?|pdf|png|jpg)$", text, re.I):
        return "path", text if "://" in text else "https://" + text
    close = [n for n in apps if name and f" {name} " in f" {_plain(n)} "]
    if len(close) == 1:
        return "app", apps[close[0]]
    raise RuntimeError("more than one app fits: " + ", ".join(sorted(close)[:6]) if close else f"there is no app called '{text}'" + (". To search the web for it, open google.com first" if len(name.split()) > 3 else ""))


# The command arrives as text, so that a mistake in its spelling is noticed too. A program's own messages (NativeCommandError) aren't errors.
_RUN = """$ProgressPreference='SilentlyContinue'; [Console]::OutputEncoding=[Text.Encoding]::UTF8
try { $out = @(& ([scriptblock]::Create([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('COMMAND')))) 2>&1) } catch { 'MARK' + $_.Exception.Message; exit }
$bad = @($out | Where-Object { $_ -is [Management.Automation.ErrorRecord] -and $_.FullyQualifiedErrorId -notlike 'NativeCommandError*' })
if ($bad.Count -and $bad.Count -eq $out.Count) { 'MARK' + $bad[0].Exception.Message } else { $out | Out-String -Width 200 }"""


def run_command(command: str, stopped: Callable[[], bool] = lambda: False, seconds: float = COMMAND_SECONDS) -> str:
    """Run it as a normal user, never as administrator. Returns what it printed. RuntimeError: it only printed errors."""
    mark = f"failed-{secrets.token_hex(8)}:"
    full = _RUN.replace("MARK", mark).replace("COMMAND", base64.b64encode(command.encode("utf-8")).decode())
    process = subprocess.Popen([str(POWERSHELL), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned", "-EncodedCommand", base64.b64encode(full.encode("utf-16-le")).decode()],
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=str(Path.home()), creationflags=subprocess.CREATE_NO_WINDOW)
    got: list[bytes] = []
    reader = threading.Thread(target=lambda: got.append(process.stdout.read(200_000)), daemon=True)
    reader.start()
    end = time.monotonic() + seconds
    while reader.is_alive():
        reader.join(0.05)
        if stopped() or time.monotonic() > end:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
            if stopped():
                raise Stopped
            raise RuntimeError(f"it took longer than {seconds:.0f} seconds, so I ended it")
    out = got[0].decode("utf-8", "replace").strip()
    if out.startswith(mark):  # the model must know, or it says that all is done
        raise RuntimeError(" ".join(out[len(mark):].split()) or "Windows refused it")
    return out or "(it printed nothing)"
