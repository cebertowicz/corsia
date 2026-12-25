"""Words the cleanup writes to the passive context journal."""

from __future__ import annotations

from collections import Counter
import json
from datetime import datetime, tzinfo

from infra.passive_digest import NOTE_LINE_LIMIT

#: Approved file keep and cleanup design, project owner's decision 2026-12-01: a note names at most 5 and counts the rest.
NAMED_MAX = 5
KEEP_ACTION = "To keep one, call keep_file with its path exactly as quoted here."


def quoted(value: str) -> str:
    """Quote paths as data, including embedded quotes, newlines and control characters."""
    encoded = json.dumps(value, ensure_ascii=False)
    return "".join(char if char.isprintable() else json.dumps(char)[1:-1] for char in encoded)


def _not_named(projects: Counter[str | None]) -> str:
    """Why entries are only counted, with how many each project holds; None when nobody could tell."""
    if None in projects:
        return "not named here: cleanup could not check which projects are set to Local models only"
    ordered = sorted(projects.items(), key=lambda item: (-item[1], str(item[0])))
    named = ", ".join(f"{quoted(str(name))}: {count}" for name, count in ordered[:NAMED_MAX])
    more = len(ordered) - NAMED_MAX
    rest = f", and {more} more" if more > 0 else ""
    where = "a project" if len(ordered) == 1 else "projects"
    return f"not named here: held in {where} set to Local models only ({named}{rest})"


def leaving_note(night: str, items: dict[str, str], zone: tzinfo | None, unnamed: Counter[str | None]) -> str:
    lines = []
    if items:
        ordered = sorted((datetime.fromisoformat(when), path) for path, when in items.items())
        named = "; ".join(f"{quoted(path)} on or after {when.astimezone(zone).date().isoformat()}"
                          for when, path in ordered[:NAMED_MAX])
        more = len(ordered) - NAMED_MAX
        rest = f"; and {more} more" if more > 0 else ""
        lines.append(f"{_yours(len(ordered))} due to leave unless kept "
                     f"(dates are this computer's local dates): {named}{rest}. {KEEP_ACTION}")
    if count := unnamed.total():
        lines.append(f"{_yours(count)} due to leave within 2 days, {_not_named(unnamed)}.")
    return f"File cleanup, night of {night}: " + " ".join(lines)


def _yours(count: int) -> str:
    return "1 of your files or folders was" if count == 1 else f"{count} of your files or folders were"


def _entries(count: int) -> str:
    return "1 entry" if count == 1 else f"{count} entries"


def _was(count: int) -> str:
    return "was" if count == 1 else "were"


def _summary(night, names, counted, unchecked, withheld, omitted) -> str | None:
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
    if count := withheld["stuck"].total():
        lines.append(f"It could not remove {_entries(count)}, {_not_named(withheld['stuck'])}.")
    if count := counted["stuck"]:
        lines.append(f"{_entries(count)} it could not remove on earlier nights, already named, {_was(count)} still there.")
    if undeclared:
        lines.append(f"The workspace's top folder had {_entries(len(undeclared))} CORSIA doesn't declare. "
                     f"Cleanup never removes these: {', '.join(quoted(name) for name, _ in undeclared)}.")
    if count := withheld["undeclared"].total():
        lines.append(f"The workspace's top folder had {_entries(count)} CORSIA doesn't declare, "
                     f"{_not_named(withheld['undeclared'])}.")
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


def corsia_note(night: str, untold: dict, counted: dict, unchecked: dict,
                withheld: dict[str, Counter[str | None]]) -> tuple[str | None, list[tuple[str, str]]]:
    """Render whole names inside one note and return just the names it includes."""
    names: dict[str, list[tuple[str, str | None]]] = {kind: [] for kind in untold}
    included = []
    remaining = sum(len(items) for items in untold.values())
    for kind in names:
        for name, reason in sorted(untold[kind].items()):
            names[kind].append((name, reason))
            proposal = _summary(night, names, counted, unchecked, withheld, remaining - 1)
            if len(proposal or "") > NOTE_LINE_LIMIT:
                names[kind].pop()
                continue
            included.append((kind, name))
            remaining -= 1
    return _summary(night, names, counted, unchecked, withheld, remaining), included
