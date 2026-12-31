"""The loop: look, ask the model for one step, ask the person, do it, look again."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Callable

from . import auto as automatic, report, steps
from .model import NoModel, Stopped
from .steps import Item, Step, View

MOST = 25
THEY_SAID_DONE = "You said that it is done."


@dataclass
class End:
    how: str  # finished, stuck, declined, stopped, problem, too long
    text: str = ""
    done: list[str] = field(default_factory=list)


def run(goal: str, screen, model, approve: Callable[[str, str, str], bool | str], tell: Callable[[str], None] = lambda text: None,
        stopped: Callable[[], bool] = lambda: False, most: int = MOST, before: list[str] = (), note: Callable[[dict], None] = lambda event: None,
        auto: Callable[[], bool] = lambda: False, pause: float = 0.6) -> End:
    """approve(question, why, warning) must return True for every single step, or "done" to end here because the request is done. screen: look() -> View, use(step, item) -> output. note: gets what happened, for the report.

    auto: while it says True, approve() is only called for steps that automatic.asks() picks. The person can still stop during the pause."""
    done: list[str] = []
    learned = getattr(model, "learned_history", False)  # our own trained model
    refused = lambda step, item, reason: f"{steps.past(step, item)} - this FAILED: {reason}" if learned and step and step.do not in ("finished", "stuck") else f"refused: {reason}"
    wrong, last, same, shown = 0, None, 0, None
    chosen: list[tuple[str, str, str]] = []
    asked: set[tuple[str, str]] = set()
    used: list[tuple[Step, Item | None]] = []
    for _ in range(most * 2):
        if stopped():
            return End("stopped", "", done)
        if len(done) >= most:
            break
        try:
            start = time.monotonic()
            view: View = screen.look()
            note(report.seen(view, time.monotonic() - start))
            if shown and done and not learned and "FAILED" not in done[-1] and shown[0] in ("press", "double_press", "right_press", "key", "scroll"):
                done[-1] += steps.changed(shown[1], view)
            if shown and shown[0] not in ("command", "wait"):
                note({"after the step": "no change seen" if "no change" in steps.changed(shown[1], view) else "the window changed"})
            shown = None
            start, said = time.monotonic(), ""
            if learned:
                step = model.choose(goal, view, done, before, stopped)
            else:
                said = model.ask(steps.messages(goal, view, done, before), steps.schemas(view), stopped)
                step = steps.parse(said)
            took = time.monotonic() - start
        except Stopped:
            return End("stopped", "", done)
        except NoModel as e:
            return End("problem", str(e), done)
        item = next((i for i in view.items if step and i.number == step.target), None)
        note(report.chosen(step, item, view, took) if step else report.not_a_step(said, took))
        fault = ("the answer wasn't one of the possible steps" if not step else
                 f"there is no item {step.target} in the list" if step.do in steps.NEEDS_TARGET and not item else
                 f"'{item.name}' isn't a box to type in" if step.do == "type" and not steps.takes_text(item) else steps.refusal(step, item))
        if not fault and step.do in ("command", "open", "window") and (step.do, "", step.text) == last:
            fault = f"this was just done: {steps.past(step, None)}. Use its result or do something else"
        if fault:
            wrong += 1
            note({"refused": report.about(fault, item)})
            tell(f"The model's step was refused: {fault}.")
            if wrong >= 4:
                return End("problem", "The model kept choosing steps that aren't possible.", done)
            done.append(refused(step, item, fault))
            continue
        if (doubt := steps.second_thought(step, item, view, chosen)) and (view.title, item.name) not in asked:
            asked.add((view.title, item.name))
            note({"asked to think again": report.about(doubt, item)})
            done.append(refused(step, item, doubt))
            continue
        if step.do in ("finished", "stuck"):
            return End(step.do, step.text.strip(), done)
        now = (step.do, item.name if item else "", step.text)
        same = same + 1 if now == last else 1
        last = now
        if same > 3 and step.do not in ("scroll", "wait"):
            return End("problem", "The model kept repeating the same step.", done)
        by_itself = auto()
        warning = automatic.asks(step, item, view, goal, used) if by_itself else steps.warning(step, item, view)
        if by_itself and not warning:
            tell("Next: " + re.sub(r"\?(?=\n\n|$)", "", steps.plain(step, item, view), count=1).replace("\n\n", ": "))
            end = time.monotonic() + pause
            while time.monotonic() < end and not stopped():
                time.sleep(0.02)
            answer = True
            note({"person": "not asked (Auto)"})
        else:
            answer = approve(steps.plain(step, item, view), step.why, warning)
            note({"person": {"done": "it's done already", True: "yes"}.get(answer, "no"), **({"warned": report.about(warning, item)} if warning else {}), **({"mode": "Auto"} if by_itself else {})})
        if answer == "done":  # the person sees that nothing more is needed
            return End("finished", THEY_SAID_DONE, done)
        if not answer:
            return End("stopped" if stopped() else "declined", "", done)
        if stopped():
            return End("stopped", "", done)
        try:
            out = screen.use(step, item) or ""
        except Stopped:
            return End("stopped", "", done)
        except Exception as e:
            wrong += 1
            note({"FAILED": report.about(str(e), item)})
            done.append(f"{steps.past(step, item)} - this FAILED: {str(e)[:200]}")
            tell(f"That didn't work: {str(e)[:200]}")
            if wrong >= 5:
                return End("problem", "Too many steps failed.", done)
            continue
        if step.do == "command":
            note({"printed": f"{len(out)} letters" if out and out != "(it printed nothing)" else "nothing"})
        elif out:
            note({"app": report.about(out, item)})
        shown = (step.do, view)
        used.append((step, item))
        if step.do == "press" and item:
            chosen.append((view.title, item.kind, item.name))
        done.append(steps.past(step, item) + (f"\n   output: {out[:1500]}" if out else ""))
        tell(steps.past(step, item)[:1].upper() + steps.past(step, item)[1:] + "." + (f"\n{out[:1500]}" if out else ""))
    return End("too long", f"It wasn't finished after {len(done)} steps.", done)
