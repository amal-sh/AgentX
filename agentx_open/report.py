"""One readable file about how the requests went, for the person to check and send to us themselves. Nothing is sent from here.

It says what the model chose, how the app reacted and how long it took. It leaves out what was typed, what commands printed,
the answers, the texts in the windows, their titles, and the names in lists such as chats and files.
"""
from __future__ import annotations

import ctypes
import getpass
import json
import os
import platform
import re
import subprocess
import traceback
from collections import Counter
from pathlib import Path

VERSION = "2027-01-01 u"
MOST = 60  # requests in one report
LISTS = ("list item", "cell", "tree item")
ENDS = {"finished": "the model said it is finished", "stuck": "the model said it can't", "declined": "the person said no", "stopped": "stopped", "problem": "PROBLEM", "too long": "too many steps", "cut off": "NOT RECORDED: Agent X was closed or crashed in the middle"}


def clean(text: str, most: int = 300) -> str:
    """Without the person's name on this computer, addresses and long numbers."""
    text = " ".join(str(text).split())
    text = re.sub(re.escape(str(Path.home())), "~", text, flags=re.I)
    text = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "(mail address)", text)
    for name in {getpass.getuser(), os.environ.get("COMPUTERNAME", "")} - {""}:
        text = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", "(name)", text, flags=re.I)
    text = re.sub(r"\b(?:\d{1,3}\.){3}\d{1,3}\b|\b(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}\b", "(network address)", text, flags=re.I)
    text = re.sub(r"(https?://[^\s/?#]+)[^\s'\"]*", r"\1/...", text)
    return re.sub(r"\+?\d(?:[ -]?\d){6,}", "(number)", text)[:most]


def seen(view, seconds: float) -> dict:
    """The screen in numbers. No title, no text."""
    return {"look": view.app or "nothing yet", "shown": dict(Counter(i.kind for i in view.items)), "left out": view.left_out, "texts": len(view.texts), "new": view.new, "seconds": round(seconds, 1)}


def chosen(step, item, view, seconds: float) -> dict:
    """The model's step. What it types is only counted."""
    out = {"step": step.do, "seconds": round(seconds, 1), "why": clean(step.why, 120)}
    if item:
        out["item"] = f"{item.kind}: " + ("(a name in a list)" if item.kind in LISTS else clean(item.name, 60)) + (f" [{item.about}]" if item.about in ("on", "off", "chosen") else "")
        if (same := sum(i.name == item.name for i in view.items)) > 1:
            out["same name"] = same
    if step.do == "type":
        out["letters"] = len(step.text)
    elif step.do in ("command", "open", "key", "scroll", "wait"):
        out["text"] = clean(step.text, 300)
    elif step.do == "point" and step.spot:  # what it wanted may be a name in a picture, so only where
        out["text"] = "at {:.0%}, {:.0%}".format(*step.spot)
    return out


def about(message: str, item) -> str:
    """A message of the app, without a name from a list."""
    return clean(message.replace(item.name, "(a name in a list)") if item and item.kind in LISTS else message, 200)


def crash(e: BaseException) -> str:
    """Where our own code broke."""
    places = [f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in traceback.extract_tb(e.__traceback__)][-4:]
    return f"{type(e).__name__}: {clean(str(e), 150)} at {' > '.join(places)}"


def not_a_step(said: str, seconds: float) -> dict:
    """An answer that the app couldn't use: how it looked, without what it wanted to write."""
    return {"step": "not understood", "seconds": round(seconds, 1), "said": clean(re.sub(r'("text"\s*:\s*")(?:[^"\\]|\\.)*', r"\1...", said), 200) or "(nothing)"}


def computer() -> list[str]:
    """What matters for speed and for reading the screen."""
    out = [f"Windows {platform.version()}, language {ctypes.windll.kernel32.GetUserDefaultUILanguage():#06x}, Python {platform.python_version()}"]
    try:
        out.append(f"screen {ctypes.windll.user32.GetSystemMetrics(0)}x{ctypes.windll.user32.GetSystemMetrics(1)}, size {ctypes.windll.user32.GetDpiForSystem() * 100 // 96}%, screens {ctypes.windll.user32.GetSystemMetrics(80)}")
        kilobytes = ctypes.c_ulonglong()
        ctypes.windll.kernel32.GetPhysicallyInstalledSystemMemory(ctypes.byref(kilobytes))
        out.append(f"memory {kilobytes.value / 2**20:.0f} GB")
        said = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,memory.free", "--format=csv,noheader"], capture_output=True, text=True, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW).stdout.strip()
        out.append(f"graphics card (name, memory, free now): {said or 'unknown'}")
    except (OSError, AttributeError, subprocess.SubprocessError):
        out.append("graphics card: no NVIDIA card found")
    return out


def _cost(e: dict) -> str:
    """Why an answer took its time: how many tokens the model read and wrote, and how many of these were hidden thinking."""
    return (f"; read {e['read']}, wrote {e['wrote']}, of that thinking {e['thought']}" if "wrote" in e else "") + ("; asked not to think long" if e.get("brisk") else "")


def _line(e: dict) -> str:
    if "look" in e:
        kinds = ", ".join(f"{n} {k}" for k, n in e["shown"].items()) or "no items"
        return f"  saw {e['look']}: {kinds}" + (f"; LEFT OUT {e['left out']}" if e["left out"] else "") + (f"; {e['new']} new" if e["new"] else "") + f"; {e['texts']} texts ({e['seconds']} s)"
    if "step" in e:
        rest = [e[k] for k in ("item", "text", "said") if e.get(k)] + ([f"{e['letters']} letters"] if "letters" in e else []) + ([f"{e['same name']} items have this name"] if "same name" in e else [])
        return f"  chose {e['step']}" + (f" | {' | '.join(rest)}" if rest else "") + (f" | reason: {e['why']}" if e.get("why") else "") + f" ({e['seconds']} s{_cost(e)})"
    return "    " + ", ".join(f"{k}: {v}" for k, v in e.items())


def read(file: Path) -> tuple[list[dict], dict]:
    """The requests, and which of them really worked."""
    runs, worked, begun = [], {}, {}
    for line in file.read_text("utf-8").splitlines() if file.exists() else []:
        try:
            row = json.loads(line)
        except ValueError:
            continue  # cut off in the middle, after a crash
        if "worked" in row:
            worked[row["of"]] = row["worked"]
        elif "begun" in row:
            begun[row["begun"]] = row | {"id": row["begun"], "ended": "cut off", "steps": [], "seconds": 0}
        elif "request" in row:
            begun.pop(row.get("id"), None)
            runs.append(row)
    return sorted([*runs, *begun.values()], key=lambda r: (r["when"], r.get("id", 0))), worked


def make(file: Path, comment: str = "") -> str:
    runs, worked = read(file)
    mark = lambda r: {True: "yes", False: "NO"}.get(worked.get(r.get("id")), "not said" if r["ended"] == "finished" else "not finished")
    out = ["AGENT X OPEN - REPORT", "", "Nothing was sent. Please read this through before you send it, and delete what you don't want to share.",
           "Your requests and the commands are in it as they were written. Left out: what was typed, what commands printed, answers, window titles, and names in lists.", "",
           f"Version: {VERSION}", *computer(), "", f"Comment: {clean(comment, 2000) or '(you can write here what went wrong, or what you would like)'}", "", f"Requests: {len(runs)}" + (f", the last {MOST} are below" if len(runs) > MOST else "")]
    for model in dict.fromkeys(r.get("model", "?") for r in runs):
        mine = [r for r in runs if r.get("model", "?") == model]
        times = sorted(e["seconds"] for r in mine for e in r.get("trace", []) if "step" in e)
        out.append(f"- {clean(model)}: {len(mine)} requests; really worked: " + ", ".join(f"{k} {n}" for k, n in Counter(mark(r) for r in mine).items()) + "; ended: " + ", ".join(f"{k} {n}" for k, n in Counter(r["ended"] for r in mine).items())
                   + (f"; seconds for one answer: middle {times[len(times) // 2]}, slowest {times[-1]}" if times else ""))
    for r in runs[-MOST:]:
        out += ["", f"=== {r['when']}" + (f" | version {r['version']}" if r.get("version") else "") + f" | {clean(r.get('model', '?'))}" + (f" ({r['place']})" if r.get("place") else ""), f"Request: {clean(r['request'], 500)}"]
        out += [_line(e) for e in r["trace"]] if r.get("trace") else [f"  ({len(r.get('steps', []))} steps, no details)"]
        out += [f"End: {ENDS.get(r['ended'], r['ended'])}" + (f": {clean(r['reason'])}" if r.get("reason") else "") + f" | {r['seconds']} s | REALLY WORKED: {mark(r)}"]
    return "\n".join(out) + "\n"
