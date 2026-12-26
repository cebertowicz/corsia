"""Whether the lead who placed an ask still speaks for it (the Later pile's rule 7).

An ask's lead is the thread that ranks the ask's own project, never the one that ranks the list
being read: a project lead's set-aside reads the same in the project and in the workspace view.
A lead's Later counts only while that lead still ranks the scope, its plan isn't paused, and the
ask hasn't changed since the lead read it.
"""

from __future__ import annotations

from typing import Any, Mapping

from infra.activity_rank_scope import ranker_for
from plans.ask_place_rules import LATER, LeadView
from plans.ask_place_sources import SourceAsk
from plans.pause_authority import thread_paused_since


class Leads:
    """The leads behind one read or write; each project and each lead is looked up once."""

    def __init__(self, db, user_id: str):
        self._db, self._user_id = db, user_id
        self._current: dict[str | None, str | None] = {}
        self._known: dict[str, tuple[str, bool]] = {}

    def view(self, row: Mapping[str, Any] | None, ask: SourceAsk | None, project_id: str | None) -> LeadView | None:
        """The standing of the row's lead side for an ask of this project; None when it has no lead side."""
        if not row or not row.get("lead_place"):
            return None
        lead_id = str(row["lead_id"])
        title, paused = self._lead(lead_id)
        return LeadView(
            current=not paused and lead_id == self._ranker(project_id),
            marker_same=ask is not None and ask.version is not None and ask.version == row.get("lead_marker"),
            name=title,
        )

    def of_ask(self, row: Mapping[str, Any] | None, ask: SourceAsk) -> LeadView | None:
        """``view`` for a caller that holds only the ask: its project is its source thread's."""
        if not row or not row.get("lead_place"):
            return None
        return self.view(row, ask, project_of(self._db, ask))

    def _ranker(self, project_id: str | None) -> str | None:
        if project_id not in self._current:
            _, ranker = ranker_for(self._db, self._user_id, project_id)
            self._current[project_id] = ranker["thread_id"] if ranker else None
        return self._current[project_id]

    def _lead(self, lead_id: str) -> tuple[str, bool]:
        if lead_id not in self._known:
            found = self._db.execute("SELECT title FROM threads WHERE id=?", (lead_id,)).fetchone()
            title = str(found["title"] or "") if found else ""
            self._known[lead_id] = title or "Untitled thread", thread_paused_since(self._db, lead_id) is not None
        return self._known[lead_id]


def project_of(db, ask: SourceAsk) -> str | None:
    """The ask's project: its source thread's, as its Activity row shows it."""
    row = db.execute("SELECT project_id FROM threads WHERE id=?", (ask.thread_id,)).fetchone()
    return row["project_id"] if row else None


def spent(row: Mapping[str, Any], view: LeadView | None) -> bool:
    """A lead's Later that no longer counts, which the row's next write clears."""
    return row.get("lead_place") == LATER and not (view is not None and view.current and view.marker_same)
