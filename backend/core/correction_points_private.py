"""The one decision on which corrections, tasks and files are Local only when points are listed."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING

from core.placement_proposal import is_local_only

if TYPE_CHECKING:
    from tools.project_fence import Fence


class LocalOnly:
    """What must not leave the server in one reply; each chat and file is judged once.

    The projects' folders are read once too, however many files a page names.
    """

    def __init__(self, db: sqlite3.Connection) -> None:
        from llm.locality import cloud_off_project_ids

        self._db = db
        self._projects = cloud_off_project_ids(db=db)
        self._threads: dict[str, bool] = {}
        self._files: dict[str, bool] = {}
        self._folders: tuple[Fence, list[tuple[Path, str]]] | None = None

    def correction(self, agent_id: str, document_path: str | None) -> bool:
        """Whether a correction is protected: by its agent's chat, or by the document it was made on."""
        return self.thread(agent_id) or (document_path is not None and self.file(document_path))

    def thread(self, thread_id: str) -> bool:
        if thread_id not in self._threads:
            self._threads[thread_id] = is_local_only(self._db, thread_id)
        return self._threads[thread_id]

    def file(self, path: str) -> bool:
        """Whether a file, named absolutely or from the workspace, belongs to a Local only project.

        The project fence covers its attached repositories and a folder that doesn't resolve. The fence lists
        only folders on disk, so the stored folders are asked too: a name outlives the folder it was in.
        """
        if not self._projects:
            return False
        if path not in self._files:
            from infra.config import WORKSPACE
            from registry.shared_principals import project_holding, project_roots
            from tools.project_fence import fence_for_project

            if self._folders is None:
                self._folders = (
                    fence_for_project(WORKSPACE, self._db, None), project_roots(workspace=WORKSPACE, db=self._db))
            fence, stored = self._folders
            holding = project_holding(WORKSPACE / path, stored)
            self._files[path] = (
                holding is not None and holding[1] in self._projects
            ) or fence.matching_root(WORKSPACE / path) is not None
        return self._files[path]
