"""The loop: look, ask the model for one step, ask the person, do it, look again."""
from __future__ import annotations

import dataclasses
import re
import time
from dataclasses import dataclass, field
from typing import Callable

from . import auto as automatic, report, steps
from .model import NoModel, Stopped
from .steps import Item, Step, View

MOST = 25
LOADING = 1.5  # seconds until a second look at a window that shows almost nothing yet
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
    wrong, last, same, shown, broke = 0, None, 0, None, None
    chosen: list[tuple[str, str, str]] = []
    asked: set[tuple[str, str]] = set()
    used: list[tuple[Step, Item | None]] = []
    aim = getattr(screen, "aim", lambda *what: None)
    sees, wanted, height_first = not learned and getattr(model, "sees", False), False, False  # pictures
    for _ in range(most * 2):
        if stopped():
            return End("stopped", "", done)
        if len(done) >= most:
            break
        try:
            start = time.monotonic()
            aim()
            view: View = screen.look()
            if sees and shown and not wanted and view.title and (view.unread or len(view.items) < steps.FEW):  # after a step this mostly means that it is still loading, and a picture of that helps nobody
                end = time.monotonic() + LOADING
                while time.monotonic() < end and not stopped():
                    time.sleep(0.05)
                view = screen.look()
            note(report.seen(view, time.monotonic() - start))
            if shown and done and not learned and "FAILED" not in done[-1] and shown[0] in ("press", "double_press", "right_press", "point", "key", "scroll"):
                done[-1] += steps.changed(shown[1], view) or (" - it worked, the window changed" if shown[0] == "point" else "")  # there, no list shows what happened
            if shown and shown[0] not in ("command", "wait", "look", "read"):
                note({"after the step": "no change seen" if "no change" in steps.changed(shown[1], view) else "the window changed"})
            shown, picture = None, b""
            if sees and view.title and (wanted or view.unread or len(view.items) < steps.FEW):
                picture = screen.shot(view.items)
                note({"picture": f"{len(picture) // 1024} KB for the model" if picture else "none could be taken"})
            wanted = False
            start, said, cost = time.monotonic(), "", {}
            if learned:
                step = model.choose(goal, view, done, before, stopped)
            else:
                # A model that is slow because it thinks at length does that only after something went wrong
                brisk = {"quick": True} if getattr(model, "thinks_long", False) and not (done and ("FAILED" in done[-1] or done[-1].startswith("refused"))) else {}
                try:
                    said = model.ask(steps.messages(goal, view, done, before, sees, picture), steps.schemas(view, sees, bool(picture)), stopped, **brisk)
                except NoModel as e:
                    if not picture:
                        raise
                    sees, picture = False, b""  # this model program can't use pictures after all, or the picture was too much for it
                    note({"picture refused": str(e)})
                    said = model.ask(steps.messages(goal, view, done, before), steps.schemas(view), stopped, **brisk)
                cost = {**getattr(model, "used", {}), **({"brisk": True} if brisk else {})}
                step = steps.parse(said)
                if step and step.do == "point" and sees and view.title and (picture := picture or screen.shot(())):
                    ask = lambda question: model.ask(*question, stopped, quick=True)
                    places = steps.spots(ask(steps.where_is(step.text, picture)))
                    places = places[::-1] if height_first else places
                    where = next((s for s in places if '"yes"' in ask(steps.is_it(step.text, screen.piece(s))).lower()), None)
                    if where and where != places[0]:
                        height_first = not height_first  # this model, for example Gemma, counts the other way round: next time that is tried first
                    hit = screen.at(where, view.items) if where else None
                    step = Step("press", hit.number, "", step.why) if hit else dataclasses.replace(step, spot=where)  # with a number, its name decides whether it is risky
            took = time.monotonic() - start
        except Stopped:
            return End("stopped", "", done)
        except NoModel as e:
            return End("problem", str(e), done)
        item = next((i for i in view.items if step and i.number == step.target), None)
        note((report.chosen(step, item, view, took) if step else report.not_a_step(said, took)) | cost)
        fault = ("the answer wasn't one of the possible steps" if not step else
                 "you can't look at pictures. Use the list" if step.do in steps.SIGHT and not sees else
                 f"'{step.text[:60]}' wasn't found in the picture" if step.do == "point" and not step.spot else
                 "you have the picture already. Choose the next step" if step.do == "look" and picture else
                 "no window is open yet" if step.do == "look" and not view.title else
                 f"there is no item {step.target} in the list" if step.do in steps.NEEDS_TARGET and not item else
                 f"'{item.name}' isn't a box to type in" if step.do == "type" and not steps.takes_text(item) else steps.refusal(step, item))
        if not fault and step.do in ("command", "open", "window", "read") and (step.do, "", step.text) == last:
            fault = "this was just tried and it didn't work. Do something else" if broke == last and not learned else f"this was just done: {steps.past(step, item)}. Use its result or do something else"
        if fault:
            wrong += 1
            note({"refused": report.about(fault, item)})
            tell(f"The model's step was refused: {fault}.")
            if wrong >= 4:
                return End("problem", "The model kept choosing steps that aren't possible.", done)
            done.append(refused(step, item, fault))
            continue
        doubt = steps.second_thought(step, item, view, chosen)
        if step.do == "point" and used and used[-1][0].do == "point" and used[-1][0].text == step.text and done[-1].endswith("the window changed"):
            doubt = f"'{step.text[:60]}' was just clicked, and the window changed. If the request is done, choose finished"
        about = (view.title, item.name if item else step.text)
        if doubt and about not in asked:
            asked.add(about)
            note({"asked to think again": report.about(doubt, item)})
            done.append(refused(step, item, doubt))
            continue
        if step.do in ("finished", "stuck"):
            return End(step.do, step.text.strip(), done)
        if step.do == "read":  # nothing is done on the computer, so nobody is asked
            tell(f"Reading the text in '{item.name}'.")
            try:
                out = model.read(step.text, view, item, stopped)
            except Stopped:
                return End("stopped", "", done)
            except NoModel as e:
                return End("problem", str(e), done)
            last, shown = (step.do, "", step.text), (step.do, view)
            done.append(f"{steps.past(step, item)}\n   output: {out or 'no answer'}")
            continue
        now = (step.do, item.name if item else "", step.text)
        same = same + 1 if now == last else 1
        last = now
        if same > 3 and step.do not in ("scroll", "wait"):
            return End("problem", "The model kept repeating the same step.", done)
        aim(step, item)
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
            wanted = step.do == "look"
            out = "" if wanted else screen.use(step, item) or ""
        except Stopped:
            return End("stopped", "", done)
        except Exception as e:
            wrong, broke = wrong + 1, now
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
