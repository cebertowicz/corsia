"""Which agent is warned that files in an agent's folder are due to leave, and so may keep them.

The night's notes and ``keep_file`` both ask ``WarnedAgents``. The answer is never stored: an agent
can finish or start again between a note and the call it leads to.

Approved file keep and cleanup design, project owner's decision 2026-12-21.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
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
        self._fences: dict[str, Fence] = {}
        self._homes: dict[str | None, Path | None] = {}

    def agent_for(self, folder: Path) -> str | None:
        """The agent warned about the files in ``folder``, an agent's own ``.threads/<id>``.

        The agent itself while it is active; otherwise the nearest active agent above it that the
        project fence lets into the folder; otherwise the CORSIA agent, fenced or not. A folder that
        is not where its agent's files are kept now, or whose agent has no row, has nobody above it.
        None when no agent can be named.
        """
        from infra.corsia_agent import get_corsia_agent

        agent = self._agent(folder.name)
        if agent is None and self._spelled_otherwise(folder.name):
            return None
        if agent is not None and agent.active:
            return agent.id
        if agent is not None and self._is_home(agent, folder):
            passed = {agent.id}
            above = self._agent(agent.above)
            while above is not None and above.id not in passed:
                if above.active and not self.fenced(above.id, folder):
                    return above.id
                passed.add(above.id)
                above = self._agent(above.above)
        return get_corsia_agent(db=self._db)

    def name_of(self, folder: Path) -> str:
        """What to call the agent whose folder this is: its title, or only its id when it has none
        or keeps its files somewhere else now."""
        agent = self._agent(folder.name)
        if agent is None or not self._is_home(agent, folder):
            return folder.name
        return (agent.title or "").strip() or agent.id

    def fenced(self, agent: str, folder: Path) -> bool:
        """Whether the project fence keeps this agent out of the folder."""
        from tools.project_fence import fence_for_thread

        if agent not in self._fences:
            self._fences[agent] = fence_for_thread(agent, db=self._db)
        return self._fences[agent].matching_root(folder) is not None

    def _agent(self, agent: str | None) -> _Agent | None:
        if agent not in self._agents:
            row = self._db.execute(
                "SELECT id, project_id, title, COALESCE(parent_thread_id, spawned_by), "
                "COALESCE(lifecycle_state,'active')='active' AND COALESCE(agent_status,'active')='active' "
                "FROM threads WHERE id=?", (agent,)).fetchone()
            self._agents[agent] = _Agent(row[0], row[1], row[2], row[3], bool(row[4])) if row else None
        return self._agents[agent]

    def _is_home(self, agent: _Agent, folder: Path) -> bool:
        """Whether this is the agent's folder in its own project or workspace, not one with its id elsewhere."""
        if agent.project not in self._homes:
            home = thread_dir(self._db, agent.id, agent.project, config.WORKSPACE)
            self._homes[agent.project] = home.parent if home is not None else None
        return folder.parent == self._homes[agent.project]

    def _spelled_otherwise(self, name: str) -> bool:
        """Whether an agent has this id in other capitals: on some volumes this is then that agent's folder."""
        return self._db.execute("SELECT 1 FROM threads WHERE id=? COLLATE NOCASE", (name,)).fetchone() is not None


@dataclass(frozen=True)
class Warnings:
    """One night's warnings: what each agent is told is leaving, and how many entries no agent could be found for."""

    by_reader: dict[str, list[Leaving]] = field(default_factory=dict)
    unwarned: int = 0
    readers: dict[str, str] = field(default_factory=dict)  # by the folder of the agent whose entries they are


def find_warnings(db, leaving: Mapping[str, Mapping[str, tuple[str, bool, str]]],
                  readers: Mapping[str, str] | None = None) -> Warnings:
    """Sort one night's leaving entries, given by folder owner, by the agent warned.

    This reads folders and settings, so the night calls it outside any write transaction. To write
    that night's notes again, ``readers`` gives the agents it warned, whoever would be warned now.
    """
    folders: dict[Path, list[tuple[str, datetime, bool]]] = {}
    for owner, items in leaving.items():
        for path, (_leaves, repository, told) in items.items():
            item = (path, datetime.fromisoformat(told), repository)
            folders.setdefault(_agent_folder(owner, Path(path)), []).append(item)
    agents = WarnedAgents(db)
    by_reader: dict[str, list[Leaving]] = {}
    reader_of: dict[str, str] = {}
    unwarned: Counter[str] = Counter()
    for folder, found in folders.items():
        try:
            reader = agents.agent_for(folder) if readers is None else readers.get(str(folder))
            name = None if reader == folder.name else agents.name_of(folder)
        except Exception as error:  # Whatever could not be read, its entries are still counted.
            if readers is None or str(folder) not in readers:
                unwarned[failure_category(error)] += len(found)
                continue
            reader, name = readers[str(folder)], folder.name
        if reader is None:
            unwarned["there is no agent to warn"] += len(found)
            continue
        reader_of[str(folder)] = reader
        by_reader.setdefault(reader, []).extend(Leaving(*item, str(folder), name) for item in found)
    for reason, count in unwarned.items():
        logger.warning("file cleanup warned no agent about {} entries: {}", count, reason)
    return Warnings(by_reader, unwarned.total(), reader_of)


def _agent_folder(owner: str, entry: Path) -> Path:
    """The agent's own folder that holds this entry of its files."""
    return next(folder for folder in entry.parents if folder.name == owner and folder.parent.name == ".threads")
