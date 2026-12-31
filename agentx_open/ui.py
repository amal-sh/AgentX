"""The window: connect a model, type a request, say yes or no to each step."""
from __future__ import annotations

import ctypes
import json
import queue
import subprocess
import threading
import time
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk

from agentx import hotkey
from agentx.stop import EmergencyStop

from . import agent, model as models, own, report, screen, steps

DATA = Path(__file__).resolve().parent.parent / "data-open"
RUNS = DATA / "runs.jsonl"
REPORT = DATA.parent / "Agent X report.txt"
ASK, AUTO = "Ask me", "Auto"
TOO_FAST = 0.7  # seconds
FILE, OTHER = "Model file (GGUF)", "Other program"
GOOD, BAD, NOTE, QUIET = "#4cc38a", "#ff6b6b", "#f5b84b", "#9aa4b2"
ENDS = {"finished": ("Finished.", "good"), "stuck": ("The model says it can't do this.", "note"), "declined": ("Stopped, because you said no.", "note"),
        "stopped": ("Stopped.", "bad"), "problem": ("It ended because of a problem.", "bad"), "too long": ("It took too many steps.", "bad")}
MODES = {ASK: "It asks you before every step.", AUTO: "It asks only before risky steps. Ctrl+Alt+Q stops it."}
_user32 = ctypes.WinDLL("user32")


class Window(ctk.CTk):
    def __init__(self, stop: EmergencyStop):
        super().__init__()
        self.stop, self.model = stop, None
        self.events: queue.Queue = queue.Queue()
        self._before, self._last = [], 0  # the last few requests, and the window they were about
        self.busy, self._question, self._asked, self._answers = False, 0, 0.0, {}
        self.auto = False  # every start begins with "Ask me"
        self.title("Agent X Open")
        self.attributes("-topmost", True)
        self.resizable(False, False)
        self.protocol("WM_DELETE_WINDOW", self.leave)
        self._build()
        self.update_idletasks()
        self.geometry(f"+{self.winfo_screenwidth() - self.winfo_reqwidth() - 30}+{max(0, self.winfo_screenheight() - self.winfo_reqheight() - 420)}")
        self._hwnd = _user32.GetAncestor(self.winfo_id(), 2)
        self.after(50, self._poll)

    def _fit(self) -> None:
        """A question makes the window taller. All of it must stay on the screen, above the taskbar."""
        self.update_idletasks()
        top = max(0, min(self.winfo_y(), self.winfo_screenheight() - self.winfo_reqheight() - 110))
        if top < self.winfo_y():
            self.geometry(f"+{self.winfo_x()}+{top}")

    def _build(self) -> None:
        font, small = ctk.CTkFont("Segoe UI", 15), ctk.CTkFont("Segoe UI", 12)
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=16, pady=14)

        row = ctk.CTkFrame(body, fg_color="transparent")
        row.pack(fill="x")
        self.place = ctk.CTkOptionMenu(row, values=[*([own.NAME] if own.is_here() else []), FILE, *models.PLACES, OTHER], width=160, font=small, command=self._place_changed)
        self.place.pack(side="left", padx=(0, 8))
        self.address = ctk.CTkEntry(row, width=140, font=small, placeholder_text="127.0.0.1:8080")
        self.join = ctk.CTkButton(row, text="Connect" if own.is_here() else "Choose file", width=100, font=small, command=self.connect)
        self.join.pack(side="left", padx=(0, 8))
        self.which = ctk.CTkOptionMenu(row, values=["no model yet"], width=230, font=small, command=self._which_changed, state="disabled")
        self.which.pack(side="left")

        row = ctk.CTkFrame(body, fg_color="transparent")
        row.pack(fill="x", pady=(12, 0))
        self.entry = ctk.CTkEntry(row, width=400, height=42, font=font, placeholder_text="What should I do?")
        self.entry.pack(side="left", padx=(0, 8))
        self.entry.bind("<Return>", lambda e: self.submit())
        self.go = ctk.CTkButton(row, text="Go", width=60, height=42, font=font, command=self.submit)
        self.go.pack(side="left", padx=(0, 8))
        ctk.CTkButton(row, text="Stop", width=70, height=42, font=font, fg_color="#b3363e", hover_color="#8f2a31", command=self.halt).pack(side="left")

        row = ctk.CTkFrame(body, fg_color="transparent")
        row.pack(fill="x", pady=(10, 0))
        self.mode = ctk.CTkSegmentedButton(row, values=[ASK, AUTO], font=small, command=self._mode_changed)
        self.mode.set(ASK)
        self.mode.pack(side="left")
        self.mode_text = ctk.CTkLabel(row, text=MODES[ASK], font=small, text_color=QUIET)
        self.mode_text.pack(side="left", padx=(12, 0))

        self.ask_box = ctk.CTkFrame(body)
        self.ask_text = ctk.CTkTextbox(self.ask_box, height=110, width=520, font=font, wrap="word", fg_color="transparent", state="disabled")
        self.ask_text.pack(fill="x", padx=10, pady=(8, 0))
        self.why = ctk.CTkLabel(self.ask_box, text="", font=small, text_color=QUIET, wraplength=520, justify="left")
        self.why.pack(anchor="w", padx=16)
        self.warn = ctk.CTkLabel(self.ask_box, text="", font=ctk.CTkFont("Segoe UI", 14, "bold"), text_color=BAD, wraplength=520, justify="left")
        self.warn.pack(anchor="w", padx=16)
        row = ctk.CTkFrame(self.ask_box, fg_color="transparent")
        row.pack(anchor="w", padx=14, pady=(6, 12))
        self.yes = ctk.CTkButton(row, text="Yes", width=130, font=font, command=lambda: self.reply(True))
        self.yes.pack(side="left", padx=(0, 8))
        ctk.CTkButton(row, text="No, stop", width=90, font=font, fg_color="#4a5160", hover_color="#3b414d", command=lambda: self.reply(False)).pack(side="left")
        ctk.CTkButton(row, text="It's done already", width=130, font=font, fg_color="#2f6b45", hover_color="#275a3a", command=lambda: self.reply("done")).pack(side="left", padx=(8, 0))

        self.check_box = ctk.CTkFrame(body)  # "finished" is only what the model says
        self._check = 0
        ctk.CTkLabel(self.check_box, text="Did it really do what you asked?", font=small).pack(side="left", padx=(16, 12), pady=8)
        for text, worked in (("Yes, it worked", True), ("No", False)):
            ctk.CTkButton(self.check_box, text=text, width=70, height=26, font=small, fg_color="#4a5160", hover_color="#3b414d", command=lambda w=worked: self.checked(w)).pack(side="left", padx=(0, 8))

        self.log = ctk.CTkTextbox(body, height=190, width=550, font=ctk.CTkFont("Segoe UI", 13), wrap="word", state="disabled")
        self.log.pack(fill="both", expand=True, pady=(12, 0))
        for name, colour in (("good", GOOD), ("bad", BAD), ("note", NOTE), ("quiet", QUIET)):
            self.log.tag_config(name, foreground=colour)
        row = ctk.CTkFrame(body, fg_color="transparent")
        row.pack(fill="x", pady=(8, 0))
        ctk.CTkLabel(row, text="Ctrl+Alt+Y yes    Ctrl+Alt+N no    Ctrl+Alt+Q emergency stop", font=small, text_color=QUIET).pack(side="left")
        ctk.CTkButton(row, text="Forget", width=60, height=24, font=small, fg_color="#4a5160", hover_color="#3b414d", command=self.forget).pack(side="right")
        ctk.CTkButton(row, text="Report", width=60, height=24, font=small, fg_color="#4a5160", hover_color="#3b414d", command=self.report).pack(side="right", padx=(0, 8))
        if not own.is_here():
            self.write("Connect a model first.\n", "quiet")

    def write(self, text: str, tag: str = "") -> None:
        self.log.configure(state="normal")
        self.log.insert("end", text, tag)
        self.log.configure(state="disabled")
        self.log.see("end")

    # --- the model ---

    def _place_changed(self, place: str) -> None:
        self.address.pack_forget()
        if place == OTHER:
            self.address.pack(side="left", padx=(0, 8), before=self.join)
        self.join.configure(text="Choose file" if place == FILE else "Connect")

    def connect(self) -> None:
        if self.busy:
            return
        place, address = self.place.get(), self.address.get()
        if place == FILE:
            file = filedialog.askopenfilename(parent=self, title="Choose a model", filetypes=[("Model files", "*.gguf")])
            if not file:
                return
            job = lambda: models.from_file(file)
        elif place == own.NAME:
            job = own.start
        else:
            job = lambda: models.connect(place, address)
        self._busy(True)
        self.write("Starting the model. A big one can take a minute...\n", "quiet")
        old, self.model = self.model, None

        def work():
            try:
                if old:
                    old.close()
                new = job()
                self.events.put(("model", new, [new.name] if place in (FILE, own.NAME) else new.names()))
            except models.NoModel as e:
                self.events.put(("broken", str(e)))
            except Exception as e:
                self.events.put(("broken", f"I couldn't connect: {e}"))
        threading.Thread(target=work, daemon=True).start()

    def _mode_changed(self, mode: str) -> None:
        """Works in the middle of a request too: the next step follows the new mode."""
        self.auto = mode == AUTO
        self.mode_text.configure(text=MODES[mode], text_color=NOTE if self.auto else QUIET)

    def _which_changed(self, name: str) -> None:
        if self.model:
            self.model.name = name

    # --- a request ---

    def _busy(self, on: bool) -> None:
        self.busy = on
        for thing in (self.go, self.join, self.place):
            thing.configure(state="disabled" if on else "normal")
        self.which.configure(state="normal" if self.model and not on else "disabled")

    def _quiet_window(self, on: bool) -> None:
        """While it works, clicking Yes must not take the keyboard from the other app: that would close its open menu."""
        style = _user32.GetWindowLongW(self._hwnd, -20)
        _user32.SetWindowLongW(self._hwnd, -20, style | 0x08000000 if on else style & ~0x08000000)

    def submit(self) -> None:
        goal = self.entry.get().strip()
        if not goal or self.busy:
            return
        if not self.model:
            self.write("Connect a model first.\n", "note")
            return
        if not self.stop.listening:
            self.write("Another program uses Ctrl+Alt+Q, the emergency stop. Close it and start me again.\n", "bad")
            return
        self.check_box.pack_forget()
        self.entry.delete(0, "end")
        self.write(f"\n> {goal}\n", "quiet")
        self.stop.reset()
        self._busy(True)
        self._quiet_window(True)
        threading.Thread(target=self._work, args=(goal, self.model, self.place.get()), daemon=True).start()

    def forget(self) -> None:
        """Start fresh: the model isn't told about earlier requests any more."""
        if not self.busy:
            self._before, self._last = [], 0
            self.write("Earlier requests are forgotten.\n", "quiet")

    def checked(self, worked: bool) -> None:
        """The person knows best whether it worked."""
        self.check_box.pack_forget()
        _add({"of": self._check, "worked": worked})
        self.write("Thank you, it goes into the report.\n", "quiet")

    def report(self) -> None:
        """One readable file for the makers of Agent X. It is only written here: the person checks it and sends it."""
        if self.busy:
            return
        comment = ctk.CTkInputDialog(title="Report", text="Anything you want to tell us? For example what went wrong,\nor what would be nice to have. You can leave it empty.").get_input()
        if comment is None:
            return
        try:
            REPORT.write_text(report.make(RUNS, comment), "utf-8-sig")
        except OSError as e:
            self.write(f"I couldn't write the report: {e.strerror}\n", "bad")
            return
        self.write(f"The report is ready: {REPORT.name}, in the folder of Agent X. Nothing was sent. Please read it through, then send it yourself.\n", "good")
        subprocess.Popen(["notepad.exe", str(REPORT)])

    def _aside(self, away: bool) -> None:
        _user32.ShowWindow(self._hwnd, 0 if away else 4)  # hide, or show without taking the keyboard

    def _work(self, goal: str, model, place: str = "") -> None:
        import comtypes
        comtypes.CoInitialize()
        start, trace, number = time.monotonic(), [], time.time_ns()
        _add({"begun": number, "when": time.strftime("%Y-%m-%d %H:%M"), "model": model.name, "place": place, "request": goal})  # so that a crash in the middle leaves a trace
        try:
            desktop = screen.Desktop(lambda: self.stop.pressed, self._aside, goal, self._last)
            tell = lambda text: self.events.put(("tell", text))
            end = agent.run(goal, desktop, model, self._approve, tell, lambda: self.stop.pressed, before=self._before, note=trace.append, auto=lambda: self.auto)
            self._last = desktop.last or self._last
        except Exception as e:
            end = agent.End("problem", str(e)[:300])
            trace.append({"CRASH": report.crash(e)})
        self._before = steps.remember(self._before, goal, end.how, end.text)
        _save(goal, model.name, end, time.monotonic() - start, trace, place, number)
        self.events.put(("end", end, number))

    def _approve(self, question: str, why: str, warning: str) -> bool | str:
        number, done = time.monotonic_ns(), threading.Event()
        self._answers[number] = [done, False]
        self.events.put(("ask", number, question, why, warning))
        while not done.wait(0.05):
            if self.stop.pressed:
                return False
        return self._answers.pop(number)[1]

    def reply(self, yes: bool | str) -> None:
        if not self._question:
            return
        if yes is True and self.warn.cget("text") and time.monotonic() - self._asked < TOO_FAST:
            return  # a double-click on the question before must not approve a risky step that wasn't read
        number, self._question = self._question, 0
        self.ask_box.pack_forget()
        if number in self._answers:
            self._answers[number][1] = yes
            self._answers[number][0].set()

    def halt(self) -> None:
        self.stop.press()

    def _poll(self) -> None:
        try:
            while True:
                self._handle(*self.events.get_nowait())
        except queue.Empty:
            pass
        if self.stop.pressed and self._question:
            self.reply(False)
        self.after(50, self._poll)

    def _handle(self, kind: str, *data) -> None:
        if kind == "model":
            self.model, names = data
            self.which.configure(values=names)
            self.which.set(self.model.name)
            self._busy(False)
            self.write(f"Ready: {self.model.name}\n", "good")
            self.entry.focus_set()
        elif kind == "broken":
            self._busy(False)
            self.which.set("no model yet")
            self.write(data[0] + "\n", "bad")
        elif kind == "tell":
            self.write(data[0] + "\n")
        elif kind == "ask":
            if self.stop.pressed:
                return
            self._question, question, why, warning = data
            self._asked = time.monotonic()
            self.ask_text.configure(state="normal")
            self.ask_text.delete("1.0", "end")
            self.ask_text.insert("end", question)
            self.ask_text.configure(state="disabled")
            self.why.configure(text=f"The model's reason: {why}" if why else "")
            self.warn.configure(text=warning)
            self.ask_box.pack(fill="x", pady=(12, 0), before=self.log)
            self._fit()
        elif kind == "end":
            end, self._check = data
            text, tag = ENDS[end.how]
            self.write(text + (f" {end.text}" if end.text else "") + "\n", tag)
            self._quiet_window(False)
            self._busy(False)
            if end.how == "finished" and end.text == agent.THEY_SAID_DONE:
                _add({"of": self._check, "worked": True})  # the green button said so already
            elif end.how == "finished":  # only then can it have worked. The next request hides the question again
                self.check_box.pack(fill="x", pady=(12, 0), before=self.log)
                self._fit()
        elif kind == "key":
            self.reply(data[0])

    def leave(self) -> None:
        self.stop.press()
        if self.model:
            self.model.close()
        self.destroy()


def _save(goal: str, name: str, end: agent.End, seconds: float, trace: list[dict] = (), place: str = "", number: int = 0) -> int:
    """A list of test results on this computer. What was typed and what commands printed is left out."""
    import re
    done = [re.sub(r"typed '.*' into", "typed something into", d.split("\n   output:")[0], flags=re.S) for d in end.done]
    number = number or time.time_ns()
    reason = {"reason": end.text} if end.text and end.how in ("problem", "too long", "stuck") else {}  # an answer may be private
    _add({"id": number, "when": time.strftime("%Y-%m-%d %H:%M"), "model": name, "place": place, "request": goal, "ended": end.how, **reason, "steps": done, "trace": list(trace), "seconds": round(seconds)})
    return number


def _add(row: dict) -> None:
    try:
        DATA.mkdir(exist_ok=True)
        with RUNS.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def main() -> int:
    if ctypes.windll.shell32.IsUserAnAdmin():
        ctypes.windll.user32.MessageBoxW(None, "Agent X Open won't run as administrator. Please start it normally.", "Agent X Open", 0x40)
        return 1
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # so that mouse clicks land in the right place on every screen
    except OSError:
        pass
    stop = EmergencyStop()
    stop.listen()
    ctk.set_appearance_mode("dark")
    window = Window(stop)
    hotkey.listen("Y", lambda: window.events.put(("key", True)))
    hotkey.listen("N", lambda: window.events.put(("key", False)))
    if not stop.listening:
        window.write("Another program uses Ctrl+Alt+Q (the emergency stop), so I can't work until it is closed.\n", "bad")
    if own.is_here():
        window.after(200, window.connect)  # our own model is ready without choosing anything
    window.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
