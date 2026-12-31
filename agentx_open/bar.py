"""The window: a chat bar at the bottom of the screen. Bar decides what it shows, Shell is the real window, bar.html draws it."""
from __future__ import annotations

import ctypes
import json
import queue
import subprocess
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Callable

from agentx import hotkey
from agentx.stop import EmergencyStop

from . import agent, model as models, overlay, own, report, screen, steps

DATA = Path(__file__).resolve().parent.parent / "data-open"
RUNS = DATA / "runs.jsonl"
REPORT = DATA.parent / "Agent X report.txt"
ASK, AUTO = "Ask me", "Auto"
FILE, OTHER = "Model file", "Other app"
THEMES = ["Lavender", "Retro", "Gold"]  # their colours are in bar.html
TOO_FAST = 0.7  # seconds
SHORT = 3.0  # seconds that a small message stays
KEPT = 20  # requests in the list of earlier ones
ENDS = {"finished": "Finished.", "stuck": "The model says it can't do this.", "declined": "Stopped, because you said no.",
        "stopped": "Stopped.", "problem": "It ended because of a problem.", "too long": "It took too many steps."}


class Bar:
    """Everything the bar knows. The page only shows state() and sends back what was clicked, through do()."""

    def __init__(self, stop: EmergencyStop, show: Callable[[dict], None] = lambda state: None):
        self.stop, self.show, self.model = stop, show, None
        self.events: queue.Queue = queue.Queue()
        self.busy, self.auto = False, False  # every start begins with "Ask me"
        self.places = [*([own.NAME] if own.is_here() else []), *models.PLACES, FILE, OTHER]
        self.place, self.link, self.names, self.file, self.trouble = "", "off", [], "", ""  # link: off, wait, on
        self.chats: list[dict] = []  # the requests of this session, with their steps
        self.line, self.dot, self._note, self._until = "", "idle", "", 0.0
        self.question, self._asked, self._answers = None, 0.0, {}
        self.check, self.taken, self.alive = 0, 0, True
        self.theme = _saved_theme()
        self._before, self._last = [], 0  # the last few requests for the model, and the window they were about
        self.pick_file: Callable[[], str] = lambda: ""
        self.aside: Callable[[bool], None] = lambda away: None
        self.quiet: Callable[[bool], None] = lambda on: None
        self.close: Callable[[], None] = lambda: None
        self.mark: Callable = lambda spot=None: None

    def state(self) -> dict:
        note = self._note if time.monotonic() < self._until else ""
        last = f"Last: {self.chats[-1]['say']}" if self.chats else "Ready"
        return {"line": note or self.line or {"on": last, "wait": "Starting the model", "off": "Connect a model in the settings"}[self.link],
                "dot": "do" if self.link == "wait" and not note else self.dot, "strong": bool(note or self.line), "busy": self.busy, "question": None if note else self.question, "check": bool(self.check) and not note, "taken": self.taken,
                "chats": self.chats, "auto": self.auto, "places": self.places, "place": self.place, "link": self.link, "names": self.names, "name": self.model.name if self.model else "",
                "needs": {FILE: "file", OTHER: "address"}.get(self.place, ""), "file": self.file, "trouble": self.trouble, "themes": THEMES, "theme": self.theme}

    # --- from the page and from the working thread, handled one after the other ---

    def do(self, name: str, *args) -> None:
        if name == "halt":
            self.stop.press()  # at once, not in the queue
        self.events.put((name, *args))

    def loop(self) -> None:
        while self.alive:
            try:
                self.turn(0.05)
            except Exception as e:  # the Yes and Stop buttons must keep working
                self._say(f"Something went wrong in the window: {str(e)[:200]}")

    def turn(self, wait: float = 0) -> None:
        """Handle what happened, and show it if it changes anything."""
        old = self._note and time.monotonic() >= self._until
        if old:
            self._note = ""
        try:
            kind, *data = self.events.get(timeout=wait) if wait else self.events.get_nowait()
        except queue.Empty:
            kind = ""
        if kind in ("submit", "reply", "halt", "rate", "mode", "choose", "which", "choose_file", "reach", "retry", "report", "forget", "theme", "leave", "model", "broken", "tell", "ask", "end", "say"):
            getattr(self, f"_{kind}")(*data)
        if self.stop.pressed and self.question:
            self._reply(False)
        if self.alive and (kind or old):
            self.show(self.state())

    def _say(self, text: str) -> None:
        self._note, self._until = text, time.monotonic() + SHORT

    # --- the model ---

    def _choose(self, place: str) -> None:
        if self.busy or self.link == "wait" or place not in self.places:
            return
        self.place, self.names, self.file, self.trouble, self.link = place, [], "", "", "off"
        if place in (FILE, OTHER):
            self._drop()
        else:
            self._connect(own.start if place == own.NAME else lambda: models.connect(place, ""))

    def _drop(self) -> None:
        old, self.model = self.model, None
        if old:
            threading.Thread(target=old.close, daemon=True).start()

    def _choose_file(self) -> None:
        if self.busy or self.link == "wait" or self.place != FILE:
            return
        if file := self.pick_file():
            self.file = Path(file).name
            self._connect(lambda: models.from_file(file))

    def _reach(self, address: str) -> None:
        if self.busy or self.link == "wait" or self.place != OTHER:
            return
        if not address.strip():
            self.trouble = "Type the address first."
        else:
            self._connect(lambda: models.connect(OTHER, address.strip()))

    def _retry(self) -> None:
        if self.place not in (FILE, OTHER):
            self._choose(self.place)

    def _connect(self, job: Callable) -> None:
        self.link, self.trouble, self.names = "wait", "", []
        old, self.model, alone = self.model, None, self.place in (FILE, own.NAME)

        def work():
            try:
                if old:
                    old.close()
                new = job()
                self.events.put(("model", new, [new.name] if alone else new.names()))
            except models.NoModel as e:
                self.events.put(("broken", str(e)))
            except Exception as e:
                self.events.put(("broken", f"I couldn't connect: {e}"))
        threading.Thread(target=work, daemon=True).start()

    def _model(self, model, names: list[str]) -> None:
        self.model, self.names, self.link = model, [] if self.place in (FILE, own.NAME) else names, "on"
        if self.place != own.NAME:
            self._say(f"Ready: {model.name}")

    def _broken(self, why: str) -> None:
        self.link, self.trouble, self.file = "off", why, ""

    def _which(self, name: str) -> None:
        if self.model and not self.busy and name in self.names:
            self.model.name = name

    # --- a request ---

    def _mode(self, auto: bool) -> None:
        self.auto = auto is True  # works in the middle of a request too: the next step follows the new mode

    def _submit(self, goal: str) -> None:
        goal = goal.strip()
        if self.busy:
            return self._say("Still working. Press Stop first.")
        if not goal:
            return
        if not self.model:
            return self._say("The model is still starting." if self.link == "wait" else "Connect a model in the settings first.")
        if not self.stop.listening:
            return self._say("Another program uses Ctrl+Alt+Q, the emergency stop. Close it and start me again.")
        self.check, self._note, self.taken = 0, "", self.taken + 1
        self.chats = [*self.chats, {"say": goal, "steps": [], "end": "", "mark": ""}][-KEPT:]
        self.stop.reset()
        self.busy, self.dot, self.line = True, "think", "Looking at the screen"
        self.quiet(True)
        threading.Thread(target=self._work, args=(goal, self.model, self.place), daemon=True).start()

    def _work(self, goal: str, model, place: str = "") -> None:
        import comtypes
        comtypes.CoInitialize()
        start, trace, number = time.monotonic(), [], time.time_ns()
        _add({"begun": number, "version": report.VERSION, "when": time.strftime("%Y-%m-%d %H:%M"), "model": model.name, "place": place, "request": goal})  # so that a crash in the middle leaves a trace
        try:
            if size := getattr(model, "context", lambda: 0)():
                trace.append({"the model is loaded with a context of": size})
            desktop = screen.Desktop(lambda: self.stop.pressed, self.aside, goal, self._last)
            desktop.mark = self.mark
            tell = lambda text: self.events.put(("tell", text))
            end = agent.run(goal, desktop, model, self.approve, tell, lambda: self.stop.pressed, before=self._before, note=trace.append, auto=lambda: self.auto)
            self._last = desktop.last or self._last
        except Exception as e:
            end = agent.End("problem", str(e)[:300])
            trace.append({"CRASH": report.crash(e)})
        self._before = steps.remember(self._before, goal, end.how, end.text)
        _save(goal, model.name, end, time.monotonic() - start, trace, place, number)
        self.events.put(("end", end, number))

    def _tell(self, text: str) -> None:
        if not self.busy:
            return
        if text.startswith("Next: "):  # Auto does this one by itself
            self.dot, self.line = "do", text[6:].split(": ")[0] if "\n" in text else text[6:]
        else:
            self.chats[-1]["steps"].append({"text": text, "ok": not text.startswith(("That didn't work", "The model's step was refused"))})
            self.dot, self.line = "think", "Looking at the screen"

    def approve(self, question: str, why: str, warning: str) -> bool | str:
        """Called by the working thread. It waits here for the person."""
        number, done = time.monotonic_ns(), threading.Event()
        self._answers[number] = [done, False]
        self.events.put(("ask", number, question, why, warning))
        while not done.wait(0.05):
            if self.stop.pressed:
                return False
        return self._answers.pop(number)[1]

    def _ask(self, number: int, question: str, why: str, warning: str) -> None:
        if self.stop.pressed:
            return
        short, _, detail = question.partition("\n\n")
        self.question = {"number": number, "text": short, "detail": detail, "warning": warning}
        self._asked, self._note, self.dot, self.line = time.monotonic(), "", "ask", short

    def _reply(self, answer: bool | str, number: int = 0) -> None:
        """number: the question that the page showed. An answer to an older one doesn't count."""
        if not self.question or answer not in (True, False, "done") or number and number != self.question["number"]:
            return
        if answer is True and self.question["warning"] and time.monotonic() - self._asked < TOO_FAST:
            return  # a double-click on the question before must not approve a risky step that wasn't read
        asked, self.question = self.question, None
        self.dot, self.line = "do", asked["text"].rstrip("?")
        if asked["number"] in self._answers:
            self._answers[asked["number"]][1] = answer
            self._answers[asked["number"]][0].set()

    def _halt(self) -> None:
        if self.busy:
            self.dot, self.line = "think", "Stopping"

    def _end(self, end: agent.End, number: int) -> None:
        self.question, self.busy = None, False
        text = end.text if end.how == "finished" and end.text else ENDS[end.how] + (f" {end.text}" if end.text else "")
        self.line, self.dot = text[:1].upper() + text[1:], "done" if end.how == "finished" else "idle" if end.how in ("declined", "stopped") else "bad"
        said_done = end.how == "finished" and end.text == agent.THEY_SAID_DONE
        self.chats[-1] |= {"end": self.line, "mark": "worked" if said_done else "not rated" if end.how == "finished" else ""}
        if said_done:
            _add({"of": number, "worked": True})
        elif end.how == "finished":  # only then can it have worked. The next request hides the question again
            self.check = number
        if said_done or end.how in ("declined", "stopped"):  # nothing to read or answer: it goes away by itself
            self._say(self.line)
            self.line, self.dot = "", "idle"
        self.quiet(False)

    def _rate(self, worked: bool) -> None:
        """The person knows best whether it worked."""
        if not self.check or worked not in (True, False):
            return
        _add({"of": self.check, "worked": worked})
        self.check, self.line, self.dot = 0, "", "idle"
        self.chats[-1]["mark"] = "worked" if worked else "didn't work"
        self._say("Thank you, it goes into the report.")

    # --- the settings ---

    def _forget(self) -> None:
        """Start fresh: the model isn't told about earlier requests any more."""
        if self.busy:
            return self._say("Still working. Press Stop first.")
        self._before, self._last, self.chats, self.check, self.line, self.dot = [], 0, [], 0, "", "idle"
        self._say("Memory cleared.")

    def _report(self) -> None:
        """One readable file for the makers of Agent X. It is only written here: the person checks it and sends it."""
        if self.busy:
            return self._say("Still working. Press Stop first.")
        try:
            REPORT.write_text(report.make(RUNS), "utf-8-sig")
        except OSError as e:
            return self._say(f"I couldn't write the report: {e.strerror}")
        self._say("The report is open in Notepad. Nothing was sent.")
        subprocess.Popen(["notepad.exe", str(REPORT)])

    def _theme(self, name: str) -> None:
        if name in THEMES:
            self.theme = name
            try:
                DATA.mkdir(exist_ok=True)
                (DATA / "theme.txt").write_text(name, "utf-8")
            except OSError:
                pass  # it is only forgotten at the next start

    def _leave(self) -> None:
        self.stop.press()
        self.alive = False
        if self.model:
            self.model.close()
        self.close()


def _save(goal: str, name: str, end: agent.End, seconds: float, trace: list[dict] = (), place: str = "", number: int = 0) -> int:
    """A list of test results on this computer. What was typed and what commands printed is left out."""
    import re
    done = [re.sub(r"typed '.*' into", "typed something into", d.split("\n   output:")[0], flags=re.S) for d in end.done]
    number = number or time.time_ns()
    reason = {"reason": end.text} if end.text and end.how in ("problem", "too long", "stuck") else {}  # an answer may be private
    _add({"id": number, "version": report.VERSION, "when": time.strftime("%Y-%m-%d %H:%M"), "model": name, "place": place, "request": goal, "ended": end.how, **reason, "steps": done, "trace": list(trace), "seconds": round(seconds)})
    return number


def _saved_theme() -> str:
    try:
        name = (DATA / "theme.txt").read_text("utf-8").strip()
    except (OSError, UnicodeDecodeError):
        name = ""
    return name if name in THEMES else THEMES[0]


def _add(row: dict) -> None:
    try:
        DATA.mkdir(exist_ok=True)
        with RUNS.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


# --- the real window ---

WIDE, TALL, ROOM, EDGE, BELOW = 700, 710, 630, 14, 180  # in units of 1/96 inch. The bar keeps ROOM above its lower edge for the lists that open upwards
RISE = 0.55  # seconds that the bar takes to come up at the start
NAMES = {"submit", "reply", "halt", "rate", "mode", "choose", "which", "choose_file", "reach", "retry", "report", "forget", "theme", "leave"}  # all that the page may ask for


def settle(part: float) -> float:
    """From 0 to 1, quick at first, and a little over 1 before the end."""
    return 1 + 2.1 * (part - 1) ** 3 + 1.1 * (part - 1) ** 2


class _Page:
    """What bar.html can call: nothing else of the app is within its reach."""

    def __init__(self, shell: "Shell"):
        self._shell = shell

    def do(self, name, *args):
        if name in NAMES:
            self._shell._bar.do(name, *args)

    def shape(self, turn, scale, boxes):
        self._shell._shape(turn, scale, boxes)

    def move(self, x, y):
        self._shell._move(x, y)

    def ready(self):
        self._shell._ready()


class Shell:
    """A window without a frame. It is always as big as the bar can get, and Windows cuts it to the shape that the page tells."""

    def __init__(self, bar: Bar, webview):
        self._bar, self._webview, self._hwnd, self._turn, self._lock = bar, webview, 0, 0, threading.Lock()
        self._boxes, self._away, self._rest, self._glow = [], False, None, None  # _rest: its place, until it has come up
        self._user32, self._gdi32 = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
        self._gdi32.CreateRoundRectRgn.restype = self._gdi32.CreateRectRgn.restype = wintypes.HRGN
        self._gdi32.CombineRgn.argtypes = [wintypes.HRGN, wintypes.HRGN, wintypes.HRGN, ctypes.c_int]
        self._gdi32.DeleteObject.argtypes = [wintypes.HRGN]
        self._user32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
        self._user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, *[ctypes.c_int] * 4, wintypes.UINT]
        self._user32.MonitorFromWindow.restype = wintypes.HANDLE
        self._user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        self._user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        page = Path(__file__).with_name("bar.html").read_text("utf-8")
        self.window = webview.create_window("Agent X Open", html=page, js_api=_Page(self), width=WIDE, height=TALL, frameless=True, easy_drag=False, on_top=True, resizable=False, hidden=True, shadow=False, text_select=True, background_color="#1B1B1E")
        self.window.events.closed += lambda: bar.alive and bar.do("leave")
        bar.show, bar.aside, bar.quiet, bar.pick_file, bar.close = self._show, self._aside, self._quiet, self._pick, self.window.destroy

    def _ready(self) -> None:
        """The page is drawn for the first time: put the window in its place and show it."""
        self._hwnd = int(self.window.native.Handle.ToInt64())
        self.window.native.update_title_bar_theme = self._plain  # pywebview calls it whenever Windows changes its colours
        self._plain()
        self._cut()  # nothing is seen until the page has told its shape
        area, scale = self._area()
        wide, tall = round(WIDE * scale), round(TALL * scale)
        left, top, below = (area.left + area.right - wide) // 2, area.bottom - tall - round(EDGE * scale), round(BELOW * scale)
        self._user32.SetWindowPos(self._hwnd, -1, left, top + below, wide, tall, 0x10)
        self._rest = left, top, below
        self._glow = overlay.Overlay(self._screen, lambda: self._bar.stop.pressed)
        self._bar.mark = self._glow.mark
        self.window.show()
        self._bar.show(self._bar.state())
        threading.Thread(target=self._bar.loop, daemon=True).start()

    def _rise(self, left: int, top: int, below: int) -> None:
        """The bar comes up from under the edge of the screen, a little too far, and settles."""
        start, part = time.monotonic(), 0.0
        while part < 1:
            part = min(1.0, (time.monotonic() - start) / RISE)
            self._user32.SetWindowPos(self._hwnd, None, left, top + round(below * (1 - settle(part))), 0, 0, 0x1 | 0x4 | 0x10)
            ctypes.windll.dwmapi.DwmFlush()  # until the next picture of the screen
        self._rest = None

    def _plain(self) -> None:
        """Without Windows' own background effect: it would fill the whole window, also where the shape is cut away."""
        ctypes.windll.dwmapi.DwmSetWindowAttribute(wintypes.HWND(self._hwnd), 38, ctypes.byref(ctypes.c_int(1)), 4)

    def _area(self) -> tuple[wintypes.RECT, float]:
        """The part of this screen without the taskbar, and its scale."""
        info = (wintypes.DWORD * 10)(40)
        self._user32.GetMonitorInfoW(self._user32.MonitorFromWindow(self._hwnd, 2), info)
        return wintypes.RECT(*(ctypes.c_long(info[i]).value for i in range(5, 9))), self._user32.GetDpiForWindow(self._hwnd) / 96

    def _screen(self) -> tuple[int, int, int, int, float]:
        """The whole screen that the bar is on, and its scale."""
        info = (wintypes.DWORD * 10)(40)
        self._user32.GetMonitorInfoW(self._user32.MonitorFromWindow(self._hwnd, 2), info)
        return *(ctypes.c_long(info[i]).value for i in range(1, 5)), self._user32.GetDpiForWindow(self._hwnd) / 96

    def _show(self, state: dict) -> None:
        if self._glow:
            self._glow.tell(state)
        self.window.run_js(f"show({json.dumps(state)})")

    def _shape(self, turn: int, scale: float, boxes: list) -> None:
        """Only these round boxes are part of the window. Everywhere else you see and click what is behind it."""
        with self._lock:
            if turn >= self._turn and self._hwnd:
                first = not self._boxes
                self._turn, self._boxes = turn, [[round(n * scale) for n in (x, y, x + w, y + h, 2 * r)] for x, y, w, h, r in boxes]
                self._cut()
                if first and self._rest:
                    threading.Thread(target=self._rise, args=self._rest, daemon=True).start()

    def _cut(self) -> None:
        whole = self._gdi32.CreateRectRgn(0, 0, 0, 0)
        for left, top, right, bottom, round_ in [] if self._away else self._boxes:
            one = self._gdi32.CreateRoundRectRgn(left, top, right + 1, bottom + 1, round_, round_)
            self._gdi32.CombineRgn(whole, whole, one, 2)
            self._gdi32.DeleteObject(one)
        self._user32.SetWindowRgn(self._hwnd, whole, True)  # Windows owns the shape from here on

    def _move(self, x: float, y: float) -> None:
        if self._rest:
            return  # still coming up
        r = wintypes.RECT()
        with self._lock:  # the page's calls come in threads of their own
            self._user32.GetWindowRect(self._hwnd, ctypes.byref(r))
            area, scale = self._area()
            wide = r.right - r.left
            left = max(area.left, min(round(r.left + x), area.right - wide))
            bottom = max(area.top + round(ROOM * scale), min(round(r.bottom + y), area.bottom))
            self._user32.SetWindowPos(self._hwnd, None, left, bottom - (r.bottom - r.top), 0, 0, 0x1 | 0x4 | 0x10)

    def _aside(self, away: bool) -> None:
        """Out of the way of a mouse click: a window without any shape can't be clicked or seen."""
        with self._lock:
            self._away = away
            self._cut()

    def _quiet(self, on: bool) -> None:
        """While it works, clicking Yes must not take the keyboard from the other app: that would close its open menu."""
        style = self._user32.GetWindowLongW(self._hwnd, -20)
        self._user32.SetWindowLongW(self._hwnd, -20, style | 0x08000000 if on else style & ~0x08000000)

    def _pick(self) -> str:
        found = self.window.create_file_dialog(self._webview.FileDialog.OPEN, file_types=("Model files (*.gguf)",))
        return found[0] if found else ""


def _message(text: str) -> int:
    ctypes.windll.user32.MessageBoxW(None, text, "Agent X Open", 0x40)
    return 1


def main() -> int:
    if ctypes.windll.shell32.IsUserAnAdmin():
        return _message("Agent X Open won't run as administrator. Please start it normally.")
    try:
        import webview
    except ImportError:
        return _message("This version has a new window. Please run Setup.bat once more, then start me again.")
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # so that mouse clicks land in the right place on every screen
    except OSError:
        pass
    stop = EmergencyStop()
    stop.listen()
    bar = Bar(stop)
    Shell(bar, webview)
    hotkey.listen("Y", lambda: bar.do("reply", True))
    hotkey.listen("N", lambda: bar.do("reply", False))
    if not stop.listening:
        bar.do("say", "Another program uses Ctrl+Alt+Q (the emergency stop), so I can't work until it is closed.")
    if own.is_here():
        bar.do("choose", own.NAME)  # our own model is ready without choosing anything
    try:
        webview.start(gui="edgechromium")
    except Exception as e:
        return _message(f"The window couldn't be opened. It needs Microsoft Edge WebView2, which Windows 11 already has.\n\n{str(e)[:300]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
