"""Screens for the user as the agents read them: the text of a screen a phone agent kept (`keep_screen`), so an answer
can show it word for word without any model writing it out again.

An agent sees one screen at a time and a log line holds 300 characters, so a step told to report three screens "exactly
as read" could never hold them: it opened them again and again to copy them (115 turns, 2026-12-23). The runtime has the
text anyway. It keeps it with the task, the orchestrator reads only a line about it in `screens`, and writes the
reference (`screen:2`) where the text goes.
"""

import re

REF = re.compile(r"!?\[[^\]\n]*\]\(\s*screen:(\d+)\s*\)|(?<![\w/:-])`?screen:(\d+)\b`?")


# What differs when only the cursor moved or the keyboard opened. Every other flag of an element ({checked}) counts.
STATE = re.compile(r" \{focused\}|\bfocused, |, focused(?=[,}])|^(?:keyboard: |--- ).*$", re.M)


def keep(state, step_id, text, caption, place):
    """Keep a screen's text with the task. One that says the same as a kept one (only the cursor moved, the keyboard
    opened) is that one. Returns its entry."""
    kept = state.setdefault("screens", [])
    for entry in kept:
        if STATE.sub("", entry["text"]) == STATE.sub("", text):
            return entry
    entry = {"ref": f"screen:{len(kept) + 1}", "caption": caption, "step": step_id, "where": place, "text": text}
    kept.append(entry)
    return entry


def view(state):
    """The kept screens as the orchestrator reads them: what each is and how long, never the text."""
    return [{**{k: v for k, v in entry.items() if k != "text"}, "lines": entry["text"].count("\n") + 1}
            for entry in state.get("screens", [])]


def resolve(message, screens, whole=True):
    """`message` with every reference turned into a block with that screen's text, a paragraph of its own. One the task
    does not hold is dropped. With `whole` off (a message still being written, sent again with every few words), the
    block only says that the text comes."""
    held = {entry["ref"]: entry["text"] for entry in screens}
    out, end = "", 0
    for match in REF.finditer(message):
        out += message[end:match.start()]
        end = match.end()
        text = held.get(f"screen:{match[1] or match[2]}")
        if text is None:
            continue
        fence = "`" * max(3, *(len(run) + 1 for run in re.findall(r"`+", text)), 0)
        # An app's text is shown, never drawn: a card's tag in it is no card (frontend/src/lib/surfaceBlocks.ts).
        text = re.sub(r"<(/?)a2ui", r"< \1a2ui", text) if whole else "..."
        out = f"{out.rstrip()}\n\n{fence}text\n{text}\n{fence}\n\n".lstrip("\n")
        end += len(message[end:]) - len(message[end:].lstrip())
    return (out + message[end:]).rstrip() if end else message
