"""Agent X's own trained 0.8B: how it is started, how it is asked, and how it answers.

Other models get long instructions and answer in JSON with numbers (steps.py). A small trained model doesn't need the
instructions, and copies a name more reliably than it looks up a number:

  press Red        type Search: shape of you        command Get-Date        finished it is Monday

A request with several parts gets one more line first, so the model keeps track:   for: open paint
"""
from __future__ import annotations

import datetime
import json
import re

from dataclasses import dataclass

from .model import ROOT, Model, from_file
from .steps import _CHAT, _ONE_KEY, KINDS, NEEDS_TARGET, Item, Step, View, most_useful, past, takes_text

SYSTEM = "You use Windows 11 for the user. Reply with the one next step."
BASE, ADDON = ROOT / "offline" / "qwen" / "Qwen3.5-0.8B-Q8_0.gguf", ROOT / "offline" / "trained" / "text-first" / "addon.gguf"
NAME = "Our trained 0.8B"
MOST_ITEMS, MOST_TEXT, MOST_WINDOWS, MOST_DONE, MOST_OUTPUT = 70, 300, 6, 10, 500


@dataclass(frozen=True)
class Style:
    """How much a trained model is shown, and what it has learned to answer."""
    items: int = MOST_ITEMS
    about: int = 60  # letters of what a box holds
    text: int = MOST_TEXT
    done: int = MOST_DONE
    output: int = MOST_OUTPUT
    larger: bool = False  # "so: a short thought" before a step, "ask a question? choice / choice", and the page of an Office window first


SMALL, LARGE = Style(), Style(80, 80, 1200, 12, 1200, True)  # the 0.8B, and the 4B (or 2B)


# Three steps that it learned for texts (see training/text_examples.py). It chooses them itself. The words themselves come afterwards, without the add-on:
#   write Text editor box: a poem about rain        change Text editor box: make it shorter
#   read Text editor box: which day is the exam     (the whole text is read, and the answer stands under "Done")
TEXTS = ("write", "change", "read")
_PLAIN_BOX = re.compile(r"search|find|address|url|filter|name|title|mail|phone|date|number", re.I)  # a few words are meant here


def _plain(text: str) -> str:
    """Names and outputs can't pretend to be part of the format."""
    return " ".join(text.replace("<|", "< |").split())


_FIRST = ("Document", "Name Box", "Formula Bar")


def office_first(items: list[Item]) -> list[Item]:
    """Office lists the page and the cells' boxes after a hundred buttons, where a small model overlooks them."""
    first: dict[str, Item] = {}
    for i in items:
        if i.kind == "box" and i.name in _FIRST:
            first.setdefault(i.name, i)
    return [*first.values(), *(i for i in items if not (i.kind == "box" and i.name in first))]


def labels(view: View, style: Style = SMALL) -> dict[str, Item]:
    """Every item that is shown, under a name of its own: Start, Start (2). A box has its own names."""
    out: dict[str, Item] = {}
    for i in most_useful(office_first(view.items) if style.larger else view.items, style.items):
        name = _plain(i.name) + (" box" if i.kind == "box" and not i.name.lower().endswith("box") else "")
        n = 1
        while (label := name if n == 1 else f"{name} ({n})") in out:
            n += 1
        out[label] = i
    return out


def screen(view: View, style: Style = SMALL) -> str:
    lines = [f"Window: {_plain(view.title) or 'none'}" + (f" ({_plain(view.app)})" if view.app and view.app != view.title else "")]
    for label, i in labels(view, style).items():
        if view.new and i.number in (1, view.new + 1):
            lines.append("New:" if i.number == 1 else "Also:")
        lines.append(f"- {label}" + (f": {_plain(i.about)[:style.about]}" if i.about else ""))
    texts = " | ".join(_plain(t) for t in view.texts)[:style.text]
    return "\n".join([*lines, *([f"Text: {texts}"] if texts else []), *(["Other windows: " + " | ".join(_plain(w)[:60] for w in view.others[:MOST_WINDOWS])] if view.others else [])])


def prompt(goal: str, view: View, done: list[str], before: list[str] = (), style: Style = SMALL) -> str:
    past = "\n".join(f"{n}. {_plain(d)[:style.output]}" for n, d in list(enumerate(done, 1))[-style.done:]) or "nothing yet"
    earlier = "Earlier requests:\n" + "\n".join(f"- {_plain(b)}" for b in before) + "\n" if before else ""
    return (f"<|im_start|>system\n{SYSTEM}<|im_end|>\n<|im_start|>user\n{screen(view, style)}\n{earlier}Done: {past}\nRequest: {_plain(goal)}<|im_end|>\n"
            "<|im_start|>assistant\n<think>\n\n</think>\n\n")


def answer(step: Step, view: View, style: Style = SMALL, first: str = "for") -> str:
    first = f"{first}: {_plain(step.why)}\n" if step.why else ""
    if step.do in (*NEEDS_TARGET, *TEXTS):
        label = next(k for k, i in labels(view, style).items() if i.number == step.target)
        return f"{first}{step.do} {label}" + (f": {_plain(step.text)}" if step.do in ("type", *TEXTS) else "")
    return f"{first}{step.do} {_plain(step.text)}".strip()


def grammar(view: View, texts: bool = False, style: Style = SMALL) -> str:
    """Only steps that are possible now. texts: the model has learned the steps in TEXTS."""
    one = lambda words: " | ".join(json.dumps(w, ensure_ascii=False) for w in words)
    every = labels(view, style)
    boxes = [k for k, i in every.items() if takes_text(i)]
    others = [_plain(w)[:60] for w in view.others[:MOST_WINDOWS]]
    ways = ['"key " key', '"scroll " ("up" | "down")', '"open " words', '"command " words', '"wait " ("1" | "2" | "5" | "10" | "30")', '("finished" | "stuck") (" " words)?']
    ways += ['"ask " words'] if style.larger else []
    rules = []
    if every:
        ways.append('("press " | "double_press " | "right_press ") item')
        rules.append(f"item ::= {one(every)}")
    if boxes:
        ways.append('"type " box ": " words')
        rules.append(f"box ::= {one(boxes)}")
    long = [k for k, i in every.items() if i.kind == "box" and not i.picks and not _PLAIN_BOX.search(i.name)]
    if texts and long:
        ways.append('"write " long ": " words')
        rules.append(f"long ::= {one(long)}")
        if full := [k for k in long if every[k].about]:  # only a text that is there can be changed or read
            ways.append('("change " | "read ") full ": " words')
            rules.append(f"full ::= {one(full)}")
    if others:
        ways.append('"window " other')
        rules.append(f"other ::= {one(others)}")
    keys = 'key ::= (hold "+")? (hold "+")? ([a-z0-9] | "enter" | "tab" | "esc" | "space" | "backspace" | "delete" | "home" | "end" | "pageup" | "pagedown" | "left" | "right" | "up" | "down" | "f" [1-9] | "f1" [0-2])\nhold ::= "ctrl" | "alt" | "shift" | "win"'
    return "\n".join(['root ::= (("for: " | "so: ") words "\\n")? step' if style.larger else 'root ::= ("for: " words "\\n")? step', "step ::= " + " | ".join(ways), *rules, keys, r"words ::= [^\n ] [^\n]*"])


def parse(said: str, view: View, style: Style = SMALL) -> Step | None:
    """None: not a step that is possible now."""
    lines = [x.strip() for x in re.sub(r"<think>.*?</think>", "", said, flags=re.S).strip().split("\n") if x.strip()]
    why = lines.pop(0).split(":", 1)[1].strip() if lines and lines[0].startswith(("for:", "so:") if style.larger else "for:") else ""
    if len(lines) != 1:
        return None
    do, _, rest = lines[0].partition(" ")
    if do not in (*KINDS, *TEXTS, *(("ask",) if style.larger else ())) or not (rest or do in ("finished", "stuck")):
        return None
    if do in (*NEEDS_TARGET, *TEXTS):
        every, text = labels(view, style), ""
        if do in ("type", *TEXTS):  # a name may hold ": " too, so the longest fitting name counts
            fits = [k for k, i in every.items() if takes_text(i) and (do == "type" or i.kind == "box") and rest.startswith(k + ": ")]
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


_LETTER = re.compile(r"^(?:(?!\b(?:about|on|for|of|saying)\b).)*\b(?:letter|e-?mail|application)\b", re.I)  # a letter, but not a poem about a letter
_LAYOUT = " Put every detail that the request doesn't tell you in square brackets, such as [Your Name], [Your Address] or [Receiver's Name]."


def letter_form(email: bool, goal: str) -> str:
    """The parts of a letter, as a grammar: small models leave parts out. What stands in each part is the model's own."""
    today = datetime.date.today()
    name = "line" if re.search(r"\bmy name\b|\bi am [A-Z]|\bi'm [A-Z]|\bfrom [A-Z]", goal) else "gap"  # not told: a gap to fill in, never an invented one
    home = "line" if re.search(r"\baddress\b|\bi live\b", goal, re.I) else "gap"
    top = "" if email else rf'{name} "\n" {home} "\n\nDate: {today.day} {today:%B %Y}\n\nTo:\n" line "\n" line "\n\n" '
    return "\n".join([rf'root ::= {top}"Subject: " line "\n\nDear " line ",\n\n" part ("\n\n" part){{0,2}} "\n\nYours sincerely,\n" {name}',
                      r'gap ::= "[Your " [A-Z] [A-Za-z ]{2,20} "]"', r"line ::= [^\n<>,.] [^\n<>]{0,100} [^\n<>,. ]", r"part ::= [A-Z] [^\n<>]+ [.!?]"])


_LETTER_PARTS = re.compile(r"(.*?^(?:Dear|Respected|Hello|Hi)\b[^\n]*\n+)(.+?)(\n+(?:Yours|Sincerely|Best|Kind|Warm|Regards|With)\b[^\n]*\n.*)", re.S | re.M)
_SHORTER = re.compile(r"\b(?:short(?:er|en)?|cut (?:it )?down|trim|brief(?:er)?|concise|summar\w+|too long|half)\b", re.I)
_LONGER = re.compile(r"\b(?:longer|lengthen|expand|more detail\w*|elaborate|too short)\b", re.I)
WITHOUT_ADDON = {"lora": [{"id": 0, "scale": 0.0}]}


def _chat(turns: list[tuple[str, str]], last: str) -> str:
    one = lambda q: f"<|im_start|>user\n{_plain_lines(q)}<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"
    return "".join(f"{one(q)}{a}<|im_end|>\n" for q, a in turns) + one(last)


def _plain_lines(text: str) -> str:
    return text.replace("<|", "< |")


def without_app(goal: str, app: str) -> str:
    """The request without "in notepad". Otherwise the text is about Notepad too."""
    names = "|".join(re.escape(n) for n in {app, app.split()[-1]} if n) if app.split() else ""
    return " ".join(re.sub(rf"\b(?:open|start|launch|in|into|on|using|with|to)\s+(?:the\s+|a\s+)?(?:{names})\b(?:\s+app)?(?:\s*,?\s*(?:and|then)\b)*", " ", goal, flags=re.I).split()).strip(" ,") or goal if names else goal


def whole_text(view: View, item: Item) -> str:
    """The list shows only the start of a long text."""
    return view.written[1] if view.written[0] == item.name and view.written[1] else item.about


def wanted_words(goal: str, text: str) -> int:
    m = re.search(r"\b(\d{1,3})[ -]?words?\b", text, re.I) or re.search(r"\b(\d{1,3})[ -]?words?\b", goal, re.I)
    return int(m[1]) if m else 0


def tidy(said: str, whole: bool, one_line: bool) -> str:
    """Only the text: no markdown signs, and no half sentence at the end."""
    said = re.sub(r"\*\*|__|^#+ *", "", said.strip(), flags=re.M).strip()
    if len(said) > 1 and said[0] in "\"\u201c" and said[-1] in "\"\u201d":
        said = said[1:-1].strip()
    if not whole and (ends := [m.end() for m in re.finditer(r"[.!?](?=\s|$)|\n", said)]):
        said = said[:ends[-1]].rstrip()
    return " ".join(said.split()) if one_line else re.sub(r"\n{3,}", "\n\n", said)


def is_here() -> bool:
    return BASE.exists() and ADDON.exists()


class Own(Model):
    """The same questions and limits as in training and in the locked test."""
    learned_history = True  # it only knows the past steps as they were written in its examples

    def choose(self, goal: str, view: View, done: list[str], before: list[str], stopped) -> Step | None:
        body = {"prompt": prompt(goal, view, done, before), "grammar": grammar(view, texts=True), "temperature": 0, "n_predict": 160, "cache_prompt": True, "stop": ["<|im_end|>"]}
        step = parse(self.wait_for(lambda: self._call("/completion", body, 60)["content"], stopped, 60), view)
        if not step or step.do not in ("write", "change"):
            return step
        item = next(i for i in view.items if i.number == step.target)
        in_chat = bool(_CHAT.search(f"{view.title} {view.app}"))  # there, a new line would send it
        if step.do == "write":
            text = self._write(without_app(goal, view.app), step.text, in_chat, stopped)
        elif item.adds:
            return Step("stuck", text="I can't change this text safely: it is long, or it has tables, pictures or links")
        else:
            text = self._change(step.text, whole_text(view, item), in_chat, stopped)
        return Step("type", step.target, text, step.why, told=past(step, item)) if text else Step("stuck", text=f"I couldn't {step.do} this text")

    def read(self, question: str, view: View, item: Item, stopped) -> str:
        """The answer from the whole text."""
        return self._say(f"Text:\n{whole_text(view, item)}\n\nQuestion: {_plain(question)}\nAnswer only from the text, in one short sentence.", 0, True, stopped)

    def _say(self, order: str, draft: int, one_line: bool, stopped, whole: bool = False, **more) -> str:
        body = {"prompt": _chat([], order), "temperature": 0.7 if draft else 0, "seed": draft, "n_predict": 1500 if whole else 450, "stop": ["<|im_end|>"], **more, **WITHOUT_ADDON}
        got = json.loads(self.wait_for(lambda: json.dumps(self._call("/completion", body, 60)), stopped, 60))
        cut = got.get("stop_type") == "limit"
        return "" if cut and whole else tidy(got["content"], not cut, one_line)  # half a text must not take the place of the person's whole one

    def _drafts(self, order, count: int, one_line: bool, stopped, keep: str = "", exact: bool = True, **more) -> str:
        """Small models can't count, so the draft that comes closest to the wanted number of words is taken. keep: a text whose dates and other numbers must stay."""
        best, ask_for, numbers = "", count, set(re.findall(r"\d+", keep))
        off = lambda t: abs(len(t.split()) - count) + count * len(numbers - set(re.findall(r"\d+", t))) / 4
        for draft in range(10):
            said = self._say(order(round(ask_for)), draft, one_line, stopped, whole=bool(keep), **more)
            ask_for = min(count * 2.5, max(count * 0.3, ask_for * (count / max(1, len(said.split()))) ** 0.5))  # too short: ask for more next time
            if not best or off(said) < off(best):
                best = said
            if off(best) <= max(1, count // (6 if keep and not exact else 20)):
                break
        return best

    def _write(self, goal: str, text: str, one_line: bool, stopped) -> str:
        letter, more = not one_line and _LETTER.search(text), {"repeat_penalty": 1.1}
        if letter:
            more |= {"grammar": letter_form("mail" in letter[0].lower(), goal), "n_predict": 800}
        order = lambda n: f"The request was: {_plain(goal)}\nWrite this text now: {_plain(text)}.{f' Use about {n} words.' if n else ''}{_LAYOUT if letter else ''} Reply with only the text itself."
        count = wanted_words(goal, text)
        return self._drafts(order, count, one_line, stopped, **more) if count else self._say(order(0), 0, one_line, stopped, **more)

    def _change(self, goal: str, text: str, one_line: bool, stopped) -> str:
        """The text as the request wants it, or "" if the model didn't change anything."""
        top, body, end = m.groups() if (m := _LETTER_PARTS.fullmatch(text)) and not one_line else ("", text, "")
        whole, text, goal = text, body, _plain(goal)  # of a letter, only the message gets shorter or longer
        now = len(text.split())
        if count := wanted_words(goal, "") or (now // 2 if _SHORTER.search(goal) else now * 3 // 2 if _LONGER.search(goal) else 0):
            said = self._drafts(lambda n: f"{text}\n\nWrite this again in about {n} words. Keep the important facts, such as dates and names. Reply with only the new text.", count, one_line, stopped, keep=text, exact=bool(wanted_words(goal, "")))
            return said and top + said + end
        if top:  # something else may be about any part of it, so the whole letter is tried first
            said = self._say(f"Text:\n{whole}\n\nChange this text: {goal}. Keep everything else the same. Reply with only the changed text.", 0, one_line, stopped, whole=True)
            if said.split() != whole.split() and _LETTER_PARTS.fullmatch(said) and said.count("\n") >= whole.count("\n") - 2:
                return said
        for draft, order in enumerate((f"Text:\n{text}\n\nChange this text: {goal}. Keep everything else the same. Reply with only the changed text.",
                                       *[f"{text}\n\nWrite this again in other words: {goal}. Reply with only the new text."] * 3)):
            said = self._say(order, max(0, draft - 1), one_line, stopped, whole=True)
            if said and said.split() != text.split():
                return top + said + end
        return ""


def start() -> Own:
    model = from_file(BASE, more=["--lora", str(ADDON), "-b", "128", "-ub", "128"], kind=Own)
    model.address, model.name = model.address.removesuffix("/v1"), NAME
    return model
