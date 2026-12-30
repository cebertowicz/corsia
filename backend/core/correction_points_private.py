"""The one decision on which corrections, tasks and files are Local only when points are listed."""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterable
from pathlib import Path

from core.placement_proposal import local_only_threads


class LocalOnly:
    """What must not leave the server in one reply; each chat and file is judged once.

    The projects' folders are read and resolved once too, however many files a page names.
    """

    def __init__(self, db: sqlite3.Connection) -> None:
        from llm.locality import cloud_off_project_ids

        self._db = db
        self._projects = cloud_off_project_ids(db=db)
        self._threads: dict[str, bool] = {}
        self._files: dict[str, bool] = {}
        self._resolved_folders: dict[str, str] = {}
        self._folders: tuple[list[str], list[tuple[Path, str]]] | None = None

    def correction(self, agent_id: str, document_path: str | None) -> bool:
        """Whether a correction is protected: by its agent's chat, or by the document it was made on."""
        return self.thread(agent_id) or (document_path is not None and self.file(document_path))

    def thread(self, thread_id: str) -> bool:
        self.judge([thread_id])
        return self._threads[thread_id]

    def judge(self, thread_ids: Iterable[str]) -> None:
        """Judge many chats in one read, before each is asked about."""
        if new := set(thread_ids) - self._threads.keys():
            private = local_only_threads(self._db, new)
            self._threads |= {thread_id: thread_id in private for thread_id in new}

    def file(self, path: str) -> bool:
        """Whether a file, named absolutely or from the workspace, belongs to a Local only project.

        The project fence covers its attached repositories and a folder that doesn't resolve. The fence lists
        only folders on disk, so the stored folders are asked too: a name outlives the folder it was in.
        """
        if not self._projects:
            return False
        if path not in self._files:
            from infra.config import WORKSPACE
            from registry.shared_principals import project_roots, resolved_project_holding
            from tools.host_path_resolution import containment_key, key_contains
            from tools.macos_path_names import system_name
            from tools.project_fence import fence_for_project

            if self._folders is None:
                # Resolved here, not per file: each read of a fenced folder's forms goes to disk.
                self._folders = (
                    [containment_key(form) for root in fence_for_project(WORKSPACE, self._db, None).roots for form in root.forms],
                    project_roots(workspace=WORKSPACE, db=self._db))
            fenced, stored = self._folders
            written = str(WORKSPACE / path)
            # Twice: before Python 3.13, realpath can answer with a path that still has a link in it.
            resolved = self._resolved(self._resolved(written))
            holding = resolved_project_holding(Path(resolved), stored)
            # As written and as it resolves. By realpath: before Python 3.13 the fence's own lookup raises
            # on a link that loops, and one such file would fail the whole list.
            places = [containment_key(place) for place in (Path(os.path.abspath(written)), system_name(Path(resolved)))]
            self._files[path] = (holding is not None and holding[1] in self._projects) or any(
                key_contains(form, place) for form in fenced for place in places)
        return self._files[path]

    def _resolved(self, written: str) -> str:
        """``os.path.realpath``, looking each folder up once however many files and folders in it are asked about."""
        folder, name = os.path.split(written)
        if not name or os.path.normpath(written) != written:
            return os.path.realpath(written)
        if folder not in self._resolved_folders:
            self._resolved_folders[folder] = self._resolved(folder)
        file = os.path.join(self._resolved_folders[folder], name)
        return os.path.realpath(file) if os.path.islink(file) else file
