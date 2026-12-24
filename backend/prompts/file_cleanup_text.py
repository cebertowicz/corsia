"""Words the cleanup writes to the passive context journal."""

from __future__ import annotations

import json
from datetime import datetime, tzinfo

from infra.passive_digest import NOTE_LINE_LIMIT

LEAVING_NAMED_MAX = 5
KEEP_ACTION = "To keep one, call keep_file with its path exactly as quoted here."


def quoted(value: str) -> str:
    """Quote paths as data, including embedded quotes, newlines and control characters."""
    encoded = json.dumps(value, ensure_ascii=False)
    return "".join(char if char.isprintable() else json.dumps(char)[1:-1] for char in encoded)


def leaving_note(night: str, items: dict[str, str], zone: tzinfo | None) -> str:
    ordered = sorted((datetime.fromisoformat(when), path) for path, when in items.items())
    named = "; ".join(f"{quoted(path)} on or after {when.astimezone(zone).date().isoformat()}"
                      for when, path in ordered[:LEAVING_NAMED_MAX])
    more = len(ordered) - LEAVING_NAMED_MAX
    rest = f"; and {more} more" if more > 0 else ""
    count = "1 of your files or folders was" if len(ordered) == 1 else f"{len(ordered)} of your files or folders were"
    return (f"File cleanup, night of {night}: {count} due to leave unless kept "
            f"(dates are this computer's local dates): {named}{rest}. {KEEP_ACTION}")


def _entries(count: int) -> str:
    return "1 entry" if count == 1 else f"{count} entries"


def _was(count: int) -> str:
    return "was" if count == 1 else "were"


def _summary(night, names, counted, unchecked, omitted) -> str | None:
    lines = []
    for earlier, reason in names["failures"]:
        if earlier == night:
            lines.append(f"It failed and its one retry did not finish: {quoted(reason)}.")
        else:
            lines.append(f"The cleanup of {earlier} did not finish: {quoted(reason)}.")
    stuck, undeclared = names["stuck"], names["undeclared"]
    if stuck:
        lines.append(f"It could not remove {_entries(len(stuck))}: "
                     f"{', '.join(quoted(path) for path, _ in stuck)}.")
    if count := counted["stuck"]:
        lines.append(f"{_entries(count)} it could not remove on earlier nights, already named, {_was(count)} still there.")
    if undeclared:
        lines.append(f"The workspace's top folder had {_entries(len(undeclared))} CORSIA doesn't declare. "
                     f"Cleanup never removes these: {', '.join(quoted(name) for name, _ in undeclared)}.")
    if count := counted["undeclared"]:
        lines.append(f"{_entries(count)} undeclared in the top folder, already named, {_was(count)} still there.")
    if count := counted["failures"]:
        lines.append(f"{count} earlier failed nights already named are awaiting delivery.")
    if count := unchecked.get("unread"):
        lines.append(f"It could not check {_entries(count)} in the work areas.")
    if reason := unchecked.get("cleanup"):
        lines.append(f"It could not complete the work-area check: {quoted(reason)}.")
    if reason := unchecked.get("workspace"):
        lines.append(f"It could not check the workspace's top folder: {quoted(reason)}.")
    if omitted:
        lines.append(f"{omitted} more remain to be named.")
    return f"File cleanup, night of {night}: " + " ".join(lines) if lines else None


def corsia_note(night: str, untold: dict, counted: dict, unchecked: dict) -> tuple[str | None, list[tuple[str, str]]]:
    """Render whole names inside one note and return just the names it includes."""
    names = {kind: [] for kind in untold}
    included = []
    remaining = sum(len(items) for items in untold.values())
    for kind in names:
        for name, reason in sorted(untold[kind].items()):
            names[kind].append((name, reason))
            proposal = _summary(night, names, counted, unchecked, remaining - 1)
            if len(proposal or "") > NOTE_LINE_LIMIT:
                names[kind].pop()
                continue
            included.append((kind, name))
            remaining -= 1
    return _summary(night, names, counted, unchecked, remaining), included
