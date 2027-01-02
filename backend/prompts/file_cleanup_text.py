"""Words the cleanup writes to the passive context journal."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
import json
from datetime import datetime, tzinfo
import os
from typing import NamedTuple

from infra.passive_digest import NOTE_LINE_LIMIT

#: Approved file keep and cleanup design, project owner's decision 2026-12-01: the note on files about to leave names
#: at most 5 and counts the rest. The CORSIA agent's report names as many as fit in one line of its digest.
#: That design says nothing of project names; naming at most 5 of those is this code's own choice.
NAMED_MAX = 5
KEEP_ACTION = (
    "Keep only what you or a later step still needs, by calling keep_file with its path exactly as quoted here. "
    "Let the rest go; the person doesn't need to hear about it."
)
AGENT_NAME_MAX = 80  # characters of another agent's name, as quoted


class Leaving(NamedTuple):
    """One entry that is due to leave, as the note of the agent warned gives it."""

    path: str
    when: datetime
    folder: str  # the folder of the agent whose entry it is
    agent: str | None  # that agent's name when it is not active; None for the reader's own entry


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


def leaving_note(night: str, items: Sequence[Leaving], zone: tzinfo | None) -> str:
    """One agent's note about all it is warned of."""
    ordered = sorted(items, key=lambda item: (item.when, item.path))

    def note(named: int, folder: bool) -> str:
        return f"File cleanup, night of {night}: {_leaving(ordered, named, zone, folder)}"

    # A path is given whole or not at all, so a note that would be too long names fewer, and gives up
    # the folder of the rest only to name one.
    most = min(len(ordered), NAMED_MAX)
    for named, folder in [*((count, True) for count in range(most, 0, -1)), (min(most, 1), False)]:
        if len(text := note(named, folder)) <= NOTE_LINE_LIMIT:
            return text
    return note(0, False)


def _leaving(ordered: Sequence[Leaving], named: int, zone: tzinfo | None, folder: bool) -> str:
    """What is leaving: the first ``named`` entries by name, grouped by agent, and the rest counted."""
    rest = ordered[named:]
    lead = f"{_whose(ordered)} due to leave unless kept"
    if not named:
        return f"{lead}, with paths too long to name here."
    lead += " (dates are this computer's local dates)"
    where = _shared_folder(rest) if folder else ""
    groups: dict[str, list[Leaving]] = {}
    for item in ordered[:named]:
        groups.setdefault(item.folder if item.agent is not None else "", []).append(item)
    listed = [(group[0].agent, "; ".join(_dated(item, zone) for item in group)) for group in groups.values()]
    if all(item.agent is None for item in ordered):
        more = f"; and {len(rest)} more{where}" if rest else ""
        return f"{lead}: {listed[0][1]}{more}. {KEEP_ACTION}"
    sentences = [f"{_from(agent)} {names}." for agent, names in listed]
    if rest:
        sentences.append(f"Not named here: {_rest(rest)}{where}.")
    return " ".join([f"{lead}.", *sentences, KEEP_ACTION])


def _dated(item: Leaving, zone: tzinfo | None) -> str:
    return f"{quoted(item.path)} on or after {item.when.astimezone(zone).date().isoformat()}"


def _from(agent: str | None) -> str:
    if agent is None:
        return "Yours:"
    return f"From {_agent_name(agent)}, not active there now:"


def _agent_name(agent: str) -> str:
    """An agent's name as quoted, cut to ``AGENT_NAME_MAX``."""
    name, kept = quoted(agent), agent[:AGENT_NAME_MAX]
    while len(name) > AGENT_NAME_MAX:
        kept = kept[:-1]
        name = quoted(f"{kept}...")
    return name


def _rest(items: Sequence[Leaving]) -> str:
    """How many entries, from how many agents."""
    folders = [item.folder for item in items if item.agent is not None]
    own = len(items) - len(folders)
    parts = [f"{own} more of yours"] if own else []
    if folders:
        parts.append(f"{len(folders)} more from {_agents(folders)}")
    return " and ".join(parts)


def _agents(folders: Iterable[str]) -> str:
    count = len(set(folders))
    return "1 agent not active there now" if count == 1 else f"{count} agents not active there now"


def _shared_folder(items: Sequence[Leaving]) -> str:
    """Where to find these entries, when one agent's folder or one folder of agents holds them all."""
    folder = os.path.commonpath([os.path.dirname(item.path) for item in items]) if items else ""
    return f", in {quoted(folder)}" if ".threads" in folder.split(os.sep) else ""


def _whose(items: Sequence[Leaving]) -> str:
    """How many entries these are and whose, up to the verb."""
    folders = [item.folder for item in items if item.agent is not None]
    if not folders:
        return _yours(len(items))
    entries = "1 file or folder" if len(items) == 1 else f"{len(items)} files or folders"
    yours = "yours and " if len(folders) < len(items) else ""
    return f"{entries}, {yours}from {_agents(folders)}, {_was(len(items))}"


def _yours(count: int) -> str:
    return "1 of your files or folders was" if count == 1 else f"{count} of your files or folders were"


def _entries(count: int) -> str:
    return "1 entry" if count == 1 else f"{count} entries"


def _was(count: int) -> str:
    return "was" if count == 1 else "were"


def _still_needed(count: int, where: str) -> str:
    """Entries moved aside that did not go back, or that may not have left: never to be taken for leftovers."""
    them, are = ("it", "It is") if count == 1 else ("them", "They are")
    return (f"It moved {_entries(count)} aside and could not put {them} back, for example because something new has "
            f"the same name. Treat {them} as still needed: don't delete {them}. {are} {where}.")


def _summary(night, names, counted, unchecked, withheld, omitted) -> str | None:
    lines = []
    for earlier, reason in names["failures"]:
        failed = ("It failed and its one retry did not finish. It runs again the next night." if earlier == night
                  else f"The cleanup of {earlier} did not finish.")
        lines.append(f"{failed} Cause, for a problem report: {quoted(reason)}.")
    wanted, stuck, undeclared = names["wanted"], names["stuck"], names["undeclared"]
    if wanted:
        places = ", ".join(quoted(path) for path, _ in wanted)
        lines.append(_still_needed(len(wanted), f"at {places}, and can be moved back under another name"))
    if count := withheld["wanted"].total():
        lines.append(_still_needed(count, _not_named(withheld["wanted"])))
    if count := counted["wanted"]:
        are, them = ("is", "it") if count == 1 else ("are", "them")
        lines.append(f"{_entries(count)} it moved aside on earlier nights, already named, "
                     f"{are} still there and still needed: don't delete {them}.")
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
    if count := unchecked.get("unwarned"):
        stay = "It stays" if count == 1 else "They stay"
        lines.append(f"It left {_entries(count)} in place that {_was(count)} due to leave, "
                     f"because it found no agent to warn. {stay} until it finds one, and it looks again each night. "
                     "There is nothing for you to do, and the person doesn't need to hear about it.")
    # Its cause is already in the note when the failure of this night is.
    if (reason := unchecked.get("cleanup")) and (night, reason) not in names["failures"]:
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
