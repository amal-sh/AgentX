"""Agent X's own trained 0.8B: how it is started, how it is asked, and how it answers.

Other models get long instructions and answer in JSON with numbers (steps.py). A small trained model doesn't need the
instructions, and copies a name more reliably than it looks up a number:

  press Red        type Search: shape of you        command Get-Date        finished it is Monday

A request with several parts gets one more line first, so the model keeps track:   for: open paint
"""
from __future__ import annotations

import json
import re

from .model import ROOT, Model, from_file
from .steps import _ONE_KEY, KINDS, NEEDS_TARGET, Item, Step, View, most_useful, takes_text

SYSTEM = "You use Windows 11 for the user. Reply with the one next step."
BASE, ADDON = ROOT / "offline" / "qwen" / "Qwen3.5-0.8B-Q8_0.gguf", ROOT / "offline" / "trained" / "free-first" / "addon.gguf"
NAME = "Our trained 0.8B"
MOST_ITEMS, MOST_TEXT, MOST_WINDOWS, MOST_DONE, MOST_OUTPUT = 70, 300, 6, 10, 500


def _plain(text: str) -> str:
    """Names and outputs can't pretend to be part of the format."""
    return " ".join(text.replace("<|", "< |").split())


def labels(view: View) -> dict[str, Item]:
    """Every item that is shown, under a name of its own: Start, Start (2). A box has its own names."""
    out: dict[str, Item] = {}
    for i in most_useful(view.items, MOST_ITEMS):
        name = _plain(i.name) + (" box" if i.kind == "box" and not i.name.lower().endswith("box") else "")
        n = 1
        while (label := name if n == 1 else f"{name} ({n})") in out:
            n += 1
        out[label] = i
    return out


def screen(view: View) -> str:
    lines = [f"Window: {_plain(view.title) or 'none'}" + (f" ({_plain(view.app)})" if view.app and view.app != view.title else "")]
    for label, i in labels(view).items():
        if view.new and i.number in (1, view.new + 1):
            lines.append("New:" if i.number == 1 else "Also:")
        lines.append(f"- {label}" + (f": {_plain(i.about)[:60]}" if i.about else ""))
    texts = " | ".join(_plain(t) for t in view.texts)[:MOST_TEXT]
    return "\n".join([*lines, *([f"Text: {texts}"] if texts else []), *(["Other windows: " + " | ".join(_plain(w)[:60] for w in view.others[:MOST_WINDOWS])] if view.others else [])])


def prompt(goal: str, view: View, done: list[str], before: list[str] = ()) -> str:
    past = "\n".join(f"{n}. {_plain(d)[:MOST_OUTPUT]}" for n, d in list(enumerate(done, 1))[-MOST_DONE:]) or "nothing yet"
    earlier = "Earlier requests:\n" + "\n".join(f"- {_plain(b)}" for b in before) + "\n" if before else ""
    return (f"<|im_start|>system\n{SYSTEM}<|im_end|>\n<|im_start|>user\n{screen(view)}\n{earlier}Done: {past}\nRequest: {_plain(goal)}<|im_end|>\n"
            "<|im_start|>assistant\n<think>\n\n</think>\n\n")


def answer(step: Step, view: View) -> str:
    first = f"for: {_plain(step.why)}\n" if step.why else ""
    if step.do in NEEDS_TARGET:
        label = next(k for k, i in labels(view).items() if i.number == step.target)
        return f"{first}{step.do} {label}" + (f": {_plain(step.text)}" if step.do == "type" else "")
    return f"{first}{step.do} {_plain(step.text)}".strip()


def grammar(view: View) -> str:
    """Only steps that are possible now."""
    one = lambda words: " | ".join(json.dumps(w, ensure_ascii=False) for w in words)
    every = labels(view)
    boxes = [k for k, i in every.items() if takes_text(i)]
    others = [_plain(w)[:60] for w in view.others[:MOST_WINDOWS]]
    ways = ['"key " key', '"scroll " ("up" | "down")', '"open " words', '"command " words', '"wait " ("1" | "2" | "5" | "10" | "30")', '("finished" | "stuck") (" " words)?']
    rules = []
    if every:
        ways.append('("press " | "double_press " | "right_press ") item')
        rules.append(f"item ::= {one(every)}")
    if boxes:
        ways.append('"type " box ": " words')
        rules.append(f"box ::= {one(boxes)}")
    if others:
        ways.append('"window " other')
        rules.append(f"other ::= {one(others)}")
    keys = 'key ::= (hold "+")? (hold "+")? ([a-z0-9] | "enter" | "tab" | "esc" | "space" | "backspace" | "delete" | "home" | "end" | "pageup" | "pagedown" | "left" | "right" | "up" | "down" | "f" [1-9] | "f1" [0-2])\nhold ::= "ctrl" | "alt" | "shift" | "win"'
    return "\n".join(['root ::= ("for: " words "\\n")? step', "step ::= " + " | ".join(ways), *rules, keys, r"words ::= [^\n ] [^\n]*"])


def parse(said: str, view: View) -> Step | None:
    """None: not a step that is possible now."""
    lines = [x.strip() for x in re.sub(r"<think>.*?</think>", "", said, flags=re.S).strip().split("\n") if x.strip()]
    why = lines.pop(0)[4:].strip() if lines and lines[0].startswith("for:") else ""
    if len(lines) != 1:
        return None
    do, _, rest = lines[0].partition(" ")
    if do not in KINDS or not (rest or do in ("finished", "stuck")):
        return None
    if do in NEEDS_TARGET:
        every, text = labels(view), ""
        if do == "type":  # a name may hold ": " too, so the longest fitting name counts
            fits = [k for k, i in every.items() if takes_text(i) and rest.startswith(k + ": ")]
            if not fits:
                return None
            rest, text = max(fits, key=len), rest[len(max(fits, key=len)) + 2:]
        return Step(do, every[rest].number, text, why) if rest in every else None
    if do == "key" and not re.fullmatch(rf"((ctrl|alt|shift|win)\+){{0,2}}({_ONE_KEY})", rest):
        return None
    if do == "window":
        rest = next((w for w in view.others if _plain(w)[:60] == rest), "")
        if not rest:
            return None
    return Step(do, 0, rest, why)


def is_here() -> bool:
    return BASE.exists() and ADDON.exists()


class Own(Model):
    """The same questions and limits as in training and in the locked test."""
    learned_history = True  # it only knows the past steps as they were written in its examples

    def choose(self, goal: str, view: View, done: list[str], before: list[str], stopped) -> Step | None:
        body = {"prompt": prompt(goal, view, done, before), "grammar": grammar(view), "temperature": 0, "n_predict": 160, "cache_prompt": True, "stop": ["<|im_end|>"]}
        step = parse(self.wait_for(lambda: self._call("/completion", body, 60)["content"], stopped, 60), view)
        label, item = next(((k, i) for k, i in labels(view).items() if step and i.number == step.target), ("", None))
        if not (item and step.do == "press" and item.kind == "slider" and takes_text(item)):
            return step
        # Its training had no sliders that can be set. It finds the right one, so it is asked one thing more: which number?
        body |= {"prompt": f"{body['prompt']}type {label}: ", "grammar": 'root ::= "-"? [0-9]+ ("." [0-9]+)?', "n_predict": 8}
        return Step("type", item.number, self.wait_for(lambda: self._call("/completion", body, 60)["content"], stopped, 60).strip(), step.why)


def start() -> Own:
    model = from_file(BASE, more=["--lora", str(ADDON), "-b", "128", "-ub", "128"], kind=Own)
    model.address, model.name = model.address.removesuffix("/v1"), NAME
    return model
