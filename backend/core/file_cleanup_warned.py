"""Which agent is warned that files in an agent's folder are due to leave, and so may keep them.

The night's notes and ``keep_file`` both ask ``WarnedAgents``. The answer is never stored: an agent
can finish or start again between a note and the call it leads to.

Approved file keep and cleanup design, project owner's decision 2026-12-21.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from loguru import logger

from core.file_cleanup_state import failure_category
from core.thread_lifecycle_paths import thread_dir
from infra import config
from prompts.file_cleanup_text import Leaving

if TYPE_CHECKING:
    from tools.project_fence import Fence


class _Agent(NamedTuple):
    id: str
    project: str | None
    title: str | None
    local_only: bool
    above: str | None  # the agent that started it
    active: bool


class WarnedAgents:
    """The answers for one night's notes or one Keep call; make a new one each time.

    A method raises when what it needs cannot be read. Who to warn is then unknown, and a caller must
    not take that for "nobody" or for the next agent up.
    """

    def __init__(self, db):
        self._db = db
        self._agents: dict[str | None, _Agent | None] = {}
        self._fences: dict[str, tuple[Fence, ...]] = {}
        self._homes: dict[str | None, Path | None] = {}
        self._conductors: dict[Path | None, str | None] | None = None

    def agent_for(self, folder: Path) -> str | None:
        """The agent warned about the files in ``folder``, an agent's own ``.threads/<id>``.

        The first of these that is active and may open the folder: the agent itself, the nearest agent
        above it, the conductor of the project that holds the folder, and the CORSIA agent. Nobody above is
        asked about a folder an active agent left in another project, or one whose agent has no row. None
        when there is no such agent: what is in the folder can then be kept by none of them.
        """
        agent = self._agent(folder.name)
        if agent is None and self._spelled_otherwise(folder.name):
            return None
        for reader in self._in_turn(agent, folder):
            if reader.active and not self.fenced(reader.id, folder):
                return reader.id
        return None

    def _in_turn(self, agent: _Agent | None, folder: Path) -> Iterator[_Agent]:
        from infra.corsia_agent import get_corsia_agent

        if agent is not None:
            yield agent
            above = None if agent.active and not self._is_home(agent, folder) else self._agent(agent.above)
            passed = {agent.id}
            while above is not None and above.id not in passed:
                yield above
                passed.add(above.id)
                above = self._agent(above.above)
        if (conductor := self._conductor(folder)) is not None:
            yield conductor
        # The designation can name a thread that was archived or deleted since.
        if (last := self._agent(get_corsia_agent(db=self._db))) is not None:
            yield last

    def name_of(self, folder: Path) -> str:
        """What to call the agent whose folder this is: its title, or only its id when it has none, keeps
        its files somewhere else now or is set to Local only. The model the reader is on doesn't matter: a
        note is read later than it is written."""
        agent = self._agent(folder.name)
        if agent is None or agent.local_only or not self._is_home(agent, folder):
            return folder.name
        return (agent.title or "").strip() or agent.id

    def project_of(self, agent: str) -> str | None:
        known = self._agent(agent)
        return known.project if known is not None else None

    def fenced(self, agent: str, folder: Path) -> bool:
        """Whether this agent is kept out of the folder."""
        return any(fence.matching_root(folder) is not None for fence in self._fences_of(agent))

    def _fences_of(self, agent: str) -> tuple[Fence, ...]:
        """The project fence, and for the CORSIA agent every project set to Local models only.

        The project's setting alone decides that, never the model the CORSIA agent is on now: a note is
        read later than it is written.
        """
        from infra.corsia_agent import get_corsia_agent
        from tools.project_fence import fence_for_project, fence_for_thread

        if agent not in self._fences:
            fences = [fence_for_thread(agent, db=self._db)]
            if agent == get_corsia_agent(db=self._db):
                fences.append(fence_for_project(Path(config.WORKSPACE), self._db, None))
            self._fences[agent] = tuple(fences)
        return self._fences[agent]

    def _conductor(self, folder: Path) -> _Agent | None:
        """The conductor of the project whose agents' folders this folder is among."""
        if self._conductors is None:
            self._conductors = {self._agents_folder(project): conductor for project, conductor in self._db.execute(
                "SELECT id, conductor_thread_id FROM projects WHERE conductor_thread_id IS NOT NULL").fetchall()}
        return self._agent(self._conductors.get(folder.parent))

    def _agent(self, agent: str | None) -> _Agent | None:
        if agent not in self._agents:
            row = self._db.execute(
                "SELECT id, project_id, title, local_only, COALESCE(parent_thread_id, spawned_by), "
                "COALESCE(lifecycle_state,'active')='active' AND COALESCE(agent_status,'active')='active' "
                "FROM threads WHERE id=?", (agent,)).fetchone()
            self._agents[agent] = _Agent(
                row[0], row[1], row[2], bool(row[3]), row[4], bool(row[5])) if row else None
        return self._agents[agent]

    def _is_home(self, agent: _Agent, folder: Path) -> bool:
        """Whether this is the agent's folder in its own project or workspace, not one with its id elsewhere."""
        return folder.parent == self._agents_folder(agent.project)

    def _agents_folder(self, project: str | None) -> Path | None:
        """The ``.threads`` folder of a project, or of the workspace."""
        if project not in self._homes:
            home = thread_dir(self._db, "agent", project, config.WORKSPACE)
            self._homes[project] = home.parent if home is not None else None
        return self._homes[project]

    def _spelled_otherwise(self, name: str) -> bool:
        """Whether an agent has this id in other capitals: on some volumes this is then that agent's folder.

        Agents' ids are made in lower case, so one read by id answers it.
        """
        return self._agent(name.lower()) is not None


@dataclass(frozen=True)
class Warnings:
    """One night's warnings: what each agent is told is leaving, and how many entries no agent is told of."""

    by_reader: dict[str, list[Leaving]] = field(default_factory=dict)
    unwarned: int = 0
    readers: dict[str, str] = field(default_factory=dict)  # by the folder of the agent whose entries they are
    projects: dict[str, str | None] = field(default_factory=dict)  # each reader's, as it was when chosen


def find_warnings(db, leaving: Mapping[str, Mapping[str, tuple[str, bool, str]]]) -> Warnings:
    """Sort one night's leaving entries, given by folder owner, by the agent warned.

    This reads folders and settings, so call it outside any write transaction.
    """
    folders: dict[Path, list[tuple[str, datetime, bool]]] = {}
    for owner, items in leaving.items():
        for path, (_leaves, repository, told) in items.items():
            item = (path, datetime.fromisoformat(told), repository)
            folders.setdefault(_agent_folder(owner, Path(path)), []).append(item)
    agents = WarnedAgents(db)
    by_reader: dict[str, list[Leaving]] = {}
    reader_of: dict[str, str] = {}
    projects: dict[str, str | None] = {}
    unwarned: Counter[str] = Counter()
    for folder, found in folders.items():
        try:
            reader = agents.agent_for(folder)
            name = None if reader == folder.name else agents.name_of(folder)
        except Exception as error:  # Whatever could not be read, its entries are still counted.
            unwarned[failure_category(error)] += len(found)
            continue
        if reader is None:
            unwarned["there is no agent that may open them"] += len(found)
            continue
        reader_of[str(folder)] = reader
        projects[reader] = agents.project_of(reader)
        by_reader.setdefault(reader, []).extend(Leaving(*item, str(folder), name) for item in found)
    for reason, count in (+unwarned).items():
        logger.warning("file cleanup warned no agent about {} entries: {}", count, reason)
    return Warnings(by_reader, unwarned.total(), reader_of, projects)


def _agent_folder(owner: str, entry: Path) -> Path:
    """The agent's own folder that holds this entry of its files."""
    return next(folder for folder in entry.parents if folder.name == owner and folder.parent.name == ".threads")
