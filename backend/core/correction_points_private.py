"""The one decision on which corrections, tasks and files are Local only when points are listed."""

from __future__ import annotations

import sqlite3

from core.placement_proposal import is_local_only


class LocalOnly:
    """What must not leave the server in one reply; each chat and file is judged once."""

    def __init__(self, db: sqlite3.Connection) -> None:
        from llm.locality import cloud_off_project_ids

        self._db = db
        self._projects = cloud_off_project_ids(db=db)
        self._threads: dict[str, bool] = {}
        self._files: dict[str, bool] = {}

    def correction(self, agent_id: str, document_path: str | None) -> bool:
        """Whether a correction is protected: by its agent's chat, or by the document it was made on."""
        return self.thread(agent_id) or (document_path is not None and self.file(document_path))

    def thread(self, thread_id: str) -> bool:
        if thread_id not in self._threads:
            self._threads[thread_id] = is_local_only(self._db, thread_id)
        return self._threads[thread_id]

    def file(self, path: str) -> bool:
        """Whether a file, named absolutely or from the workspace, is inside a Local only project."""
        if not self._projects:
            return False
        if path not in self._files:
            from infra.config import WORKSPACE
            from registry.shared_principals import document_project

            _root, project = document_project(WORKSPACE / path, workspace=WORKSPACE, db=self._db)
            self._files[path] = project in self._projects
        return self._files[path]
