"""Which work-area entries a document's text points to.

``registry.path_cards`` finds the files a message names; it knows only paths that end
in an extension, and answers for files. Here a path can name a folder, end anywhere
and be written from several roots, and what matters is which entry it is at or inside.
So the text is read for the work areas themselves, and what follows one is compared
with the entries that are really there. A path to anything else matches nothing, in
this workspace or in another install's.

In doubt a path counts, because that only keeps an entry longer. Names are compared
without regard to capitals or to how an accent is composed.

Approved file keep and cleanup design, project owner's decision 2026-12-21.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator
from fnmatch import fnmatchcase
from pathlib import Path
import re
import unicodedata
from urllib.parse import unquote

from core.file_cleanup_judge import Entry
from registry.keep_areas import AGENT_WORK_FOLDERS
from tools.filesystem_effects import expanded_globs

#: How far past its start a path is read. Longer than any path to an entry, percent-encoded too.
REACH = 4096
#: The shortest part of an agent's id that names its folder.
_SHORT_ID = 8

#: An agent's folder, whatever comes before it: ``.threads/<id>`` with something after.
_AGENT_PATH = re.compile(r"\.threads/+([\w-][\w.-]*)\*?(?=/)")
#: Where a relative path can start: not inside a longer path, a variable or a placeholder.
_START = r"(?<![\w/.~%$}>*-])(?:\./)?"
_OWN_FOLDER = re.compile(_START + rf"({'|'.join(AGENT_WORK_FOLDERS)})(?=/)")
_OWN_ITEM = re.compile(_START + r"(?=[\w.])")
_SHARED_FOLDER = re.compile(_START + r"working(?=/)")
#: A name goes on through these; anything else ends it.
_GOES_ON = re.compile(r"[\w-]|\.+\w")
#: What follows a work folder's own name when the path stops there.
_STOPS = re.compile(r"""/*(?:$|[\s"'`)\]>,;:|\\?!]|</|\.(?:$|\s))""")
#: One name as a pattern can write it, ``{a,b}`` whole.
_PATTERN = re.compile(r"""(?:\{[^{}\s]*\}|[^\s"'`)\]>,;:|\\/{}])+""")


def comparable(text: str) -> str:
    """``text`` as names in it are compared."""
    return unicodedata.normalize("NFC", text).casefold()


def _spellings(rest: str) -> set[str]:
    """What follows a work area, as written and with a link's or a shell's escapes undone."""
    return {rest, comparable(unquote(rest)), rest.replace("\\ ", " ")}


class _Names:
    """The entries of one work area, found by name at the start of a text."""

    def __init__(self) -> None:
        self._entries: dict[str, list[Path]] = defaultdict(list)
        self._lengths: set[int] = set()

    def add(self, entry: Entry) -> None:
        name = comparable(entry.name)
        self._entries[name].append(entry.path)
        self._lengths.add(len(name))

    def everything(self) -> Iterator[Path]:
        for paths in self._entries.values():
            yield from paths

    def named(self, text: str) -> Iterator[tuple[str, Path]]:
        """Each entry whose whole name ``text`` starts with, and that name."""
        for length in self._lengths:
            name = text[:length]
            if name in self._entries and not _GOES_ON.match(text, length):
                for path in self._entries[name]:
                    yield name, path

    def at(self, rest: str) -> Iterator[Path]:
        """The entries ``rest`` names, by name or by a pattern such as ``run-*``."""
        for _name, path in self.named(rest):
            yield path
        written = _PATTERN.match(rest)
        if written is None:
            return
        for pattern in expanded_globs(written[0]):
            if "*" in pattern or pattern != written[0]:
                for name, paths in self._entries.items():
                    if fnmatchcase(name, pattern):
                        yield from paths

    def below(self, rest: str) -> Iterator[Path]:
        """What a path names that goes on with ``rest`` after this folder: an entry, or the folder itself.

        The folder itself means each entry in it now. A Keep on the folder would also
        hold everything made there later.
        """
        if rest.startswith("/"):
            yield from self.at(rest.lstrip("/"))
        if _STOPS.match(rest):
            yield from self.everything()


class _AgentFolder:
    def __init__(self) -> None:
        self.items = _Names()
        self.folders = {name: _Names() for name in AGENT_WORK_FOLDERS}

    def below(self, rest: str) -> Iterator[Path]:
        """What a path names that goes on with ``rest`` after this agent's folder; nothing for the bare folder."""
        for text in _spellings(rest.lstrip("/")):
            for name, inside in self.folders.items():
                if text.startswith(name) and not _GOES_ON.match(text, len(name)):
                    yield from inside.below(text[len(name):])
            yield from self.items.at(text)


class Pointers:
    """Every entry of an install's work areas, to be found by the paths a text writes."""

    def __init__(self, workspace: Path, scopes: Iterable[Path], entries: Iterable[Entry]):
        self._agents: dict[str, list[_AgentFolder]] = defaultdict(list)
        self._shared: dict[Path, _Names] = {scope: _Names() for scope in (workspace, *scopes)}
        self._workspace = workspace
        folders: dict[tuple[Path, str], _AgentFolder] = {}
        for entry in entries:
            scope, parts = entry.folder.scope, entry.folder.parts
            if parts[0] != ".threads":
                self._shared[scope].add(entry)
                continue
            agent = folders.get((scope, parts[1]))
            if agent is None:
                agent = folders[scope, parts[1]] = _AgentFolder()
                self._agents[comparable(parts[1])].append(agent)
            (agent.folders[parts[2]] if len(parts) == 3 else agent.items).add(entry)
        self._folders = folders
        self._shared_paths = [(self._written_from(scope), names) for scope, names in self._shared.items()]

    def _written_from(self, scope: Path) -> re.Pattern[str]:
        """The shared working folder of ``scope`` written in full, or from the workspace or the home folder."""
        inside = scope.relative_to(self._workspace) if scope.is_relative_to(self._workspace) else scope
        ways = {f"{scope}/working"}
        if inside.parts:
            ways.add(f"{inside}/working")
        if scope.is_relative_to(Path.home()):
            ways.add(f"~/{scope.relative_to(Path.home())}/working")
        return re.compile(r"(?<![\w.-])(?:" + "|".join(re.escape(comparable(way)) for way in ways) + r")(?![\w-])")

    def _named_agents(self, written: str) -> Iterator[_AgentFolder]:
        """The agents ``written`` can be the id of: the whole id, or the start of it on either side."""
        yield from self._agents.get(written, ())
        for name, agents in self._agents.items():
            if name != written and min(len(name), len(written)) >= _SHORT_ID and (
                    name.startswith(written) or written.startswith(name)):
                yield from agents

    def in_text(self, text: str, *, scope: Path, agent: str | None = None, until: int | None = None) -> set[Path]:
        """The entries that paths starting before ``until`` point to; ``text`` is ``comparable``.

        ``scope`` is the workspace or project folder the document is in. ``agent`` is
        the folder of the agent whose own file it is; its paths can start in that folder.
        """
        end = len(text) if until is None else until
        found: set[Path] = set()

        def starts(pattern: re.Pattern[str]) -> Iterator[tuple[re.Match[str], str]]:
            for match in pattern.finditer(text):
                if match.start() >= end:
                    return
                yield match, text[match.end():match.end() + REACH]

        for match, rest in starts(_AGENT_PATH):
            for folder in self._named_agents(match[1]):
                found.update(folder.below(rest))
        for pattern, names in self._shared_paths:
            for _match, rest in starts(pattern):
                for spelled in _spellings(rest):
                    found.update(names.below(spelled))
        # ``working/`` alone is what every agent calls its own folder, so here only a real name counts.
        for _match, rest in starts(_SHARED_FOLDER):
            for near in {scope, self._workspace}:
                found.update(path for _name, path in self._shared[near].named(rest.lstrip("/")))
        own = self._folders.get((scope, agent)) if agent is not None else None
        if own is not None:
            for match, rest in starts(_OWN_FOLDER):
                found.update(own.folders[match[1]].below(rest))
            for match, rest in starts(_OWN_ITEM):
                quoted = text[match.start() - 1:match.start()] == "`"
                for name, path in own.items.named(rest):
                    # A plain word is no path: "state" is one only as ``state/``, or set as code.
                    if quoted or "." in name or rest.startswith("/", len(name)):
                        found.add(path)
        return found
