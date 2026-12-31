"""Auto mode: which steps still need the person's yes.

In "Ask me" the person sees every step, so steps.warning only marks what gets a red warning. In Auto nobody looks at a normal
step first. So everything that has a warning is asked here, and also what could send, confirm, run, pay or switch off
something without having a warning. When unsure, it asks.
"""
from __future__ import annotations

import re
import urllib.parse

from . import steps
from .screen import SITES
from .steps import Item, Step, View

# At the start of a button's name. Names in lists (songs, chats) aren't meant.
_DECIDES = re.compile(r"(?:ok|okay|yes|continue|finish|apply|comment|follow|unfollow|call|start call|video call|voice call|join|leave|clear|download|upload|run|open (?:anyway|file)|keep anyway|sign ?in|log ?in|sign ?up|register|create account|"
                      r"disconnect|forget|unpair|merge|add to cart|end task|quit|sleep|hibernate|import|restore|connect|authori[sz]e|enable|disable|grant|always)\b", re.I)
_GUARDS = re.compile(r"protect|firewall|defender|security|smartscreen|tamper|encrypt|bitlocker|remote|developer|camera|microphone|location|permission|access|admin|update|vpn|proxy|backup|sync|sharing|discover|script|execution|sudo", re.I)
_SCREEN = re.compile(r"\d+ ?%.*|\d{3,} ?[x×] ?\d{3,}.*|\d+(?:\.\d+)? ?Hz.*|(?:Landscape|Portrait)(?: \(flipped\))?", re.I)  # scale, resolution and the like in Settings
_SEARCH = re.compile(r"search|find|address|url|filter", re.I)
_TERMINAL = re.compile(r"\b(?:terminal|powershell|command prompt|cmd|console|registry editor|regedit|run)\b", re.I)
_WRITING = re.compile(r"notepad|\bword\b|wordpad|onenote|visual studio code|sticky notes|writer", re.I)
_OUTSIDE = re.compile(r"\\\\|//\w|\b(?:ping|tracert|nslookup|net|tnc)\b|Test-(?:Net)?Connection|Resolve-|-(?:ComputerName|CimSession|Session|Server)\b", re.I)
_SITE = re.compile(r"(?:https?://)?((?:[a-z0-9-]+\.)+[a-z]{2,})(?::\d+)?(?:[/?#]\S*)?", re.I)
_KNOWN = {urllib.parse.urlsplit(a).hostname.removeprefix("www.") for a in SITES.values()}


def strange_site(text: str, goal: str) -> bool:
    """A web address that is neither well known nor named in the request. A page could have talked the model into it."""
    text = text.strip()
    if not (m := _SITE.fullmatch(text)):
        return bool(re.match(r"[a-z][a-z0-9+.-]+:(?!\\)", text, re.I)) and not re.match(r"ms-settings:", text, re.I)  # file:, javascript: and the like
    if re.match(r"https?://[^/]*@", text, re.I):
        return True
    host = m[1].lower().removeprefix("www.")
    return host not in _KNOWN and not re.search(rf"(?<![\w.-]){re.escape(host)}(?![\w.-])", goal.lower())


def asks(step: Step, item: Item | None, view: View, goal: str, before: list[tuple[Step, Item | None]]) -> str:
    """Why the person must say yes first. Empty: it is done without asking. before: the steps that were done, oldest first."""
    if why := steps.warning(step, item, view):
        return why
    place, text = f"{view.title} {view.app}", step.text.strip()
    if step.do in ("press", "double_press", "right_press") and item:
        if item.kind not in steps._OPTION and _DECIDES.match(item.name.strip()) and "calculator" not in place.lower():
            return f"'{item.name[:60]}' may confirm or start something."
        if item.kind == "switch" and _GUARDS.search(item.name) or "windows security" in place.lower():
            return "This may change how your computer is protected."
        if item.kind in steps._OPTION and re.search(r"\bsettings\b", place, re.I) and _SCREEN.fullmatch(item.name.strip()):
            return "This may change how your whole screen looks."
        if step.do == "double_press" and re.search(r"file explorer|program manager|desktop", place, re.I):
            return "This opens a file, and it may be a program."
    if step.do == "key":
        keys = set(re.split(r"\s*\+\s*", text.lower()))
        typed = next(((s, i) for s, i in reversed(before) if s.do in ("type", "press", "double_press", "point", "open", "window")), None)
        if keys & {"enter", "return"}:
            if len(keys) > 1 or not (typed and typed[0].do == "type" and typed[1] and _SEARCH.search(typed[1].name)) and "calculator" not in place.lower():
                return "Enter may send or confirm something."
        if "space" in keys and any(s.do == "key" and "tab" in s.text.lower() for s, _ in before):
            return "This may press a button."
        if keys in ({"win", "r"}, {"win", "x"}):
            return "This opens a place where programs are started."
        if "v" in keys and keys & {"ctrl", "win"}:
            return "This pastes what you copied before."
    if step.do == "type":
        if _TERMINAL.search(place) and not re.search(r"chrome|edge|firefox|brave|opera", place, re.I):
            return "This types into a place where commands are run."
        if re.search(r"[\r\n]", step.text) and not _WRITING.search(place):
            return "A new line may send this."
        if item and re.search(r"address|url", item.name, re.I) and strange_site(text, goal):
            return "You didn't name this website."
    if step.do == "open":
        if text.startswith("\\\\"):
            return "This is on another computer."
        if _TERMINAL.search(text) and not re.search(r"[\\/]", text):
            return "This opens a place where commands are run."
        if not re.match(r"[a-z]:[\\/]|\$HOME|~[\\/]", text, re.I) and strange_site(text, goal):
            return "You didn't name this website."
    if step.do == "command" and _OUTSIDE.search(text):
        return "This contacts another computer."
    return ""
