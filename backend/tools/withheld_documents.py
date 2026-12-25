"""Which documents' names one agent may not read: those whose file sits in a Local only project it is fenced from.

A document belongs to the project its file is in, wherever its owner's chat works now, as for the
file and document tools (``tools.project_fence``).
"""

from __future__ import annotations

from functools import cache
import json
from pathlib import Path

from infra import config
from infra.project_fence import WITHHELD_LOCAL_ONLY
from plans.public import DocumentWords


def document_words(recipient: str | None, *, db) -> DocumentWords:
    """The lookup ``plans.withheld_projection`` asks: each fenced reference with the words in its place.

    A reference is an artifact id, an external id or a file path. One that names no local file is
    not in any project, so it is left out.
    """

    @cache
    def fence():
        """This reader's fence, read once for a whole answer, or None when no project is Local only."""
        from llm.locality import cloud_off_project_ids
        from tools.project_fence import fence_for_thread

        return fence_for_thread(recipient, db=db) if cloud_off_project_ids(db=db) else None

    def withheld(references: set[str]) -> dict[str, str]:
        if not references or fence() is None:
            return {}
        found = {}
        for reference, files in _files(references, db=db).items():
            roots = [fence().matching_root(Path(file)) for file in files]
            if any(root is not None and root.local_only for root in roots):
                found[reference] = WITHHELD_LOCAL_ONLY
        return found

    return withheld


def _files(references: set[str], *, db) -> dict[str, set[str]]:
    """The local files each reference may stand for."""
    from tools.artifact_tool_helpers import artifact_file, tool_path

    files: dict[str, set[str]] = {reference: set() for reference in references}
    rows = db.execute(
        "WITH asked(ref) AS (SELECT value FROM json_each(?))"
        " SELECT asked.ref, a.* FROM asked JOIN artifact_identities a ON a.id = asked.ref"
        " UNION SELECT asked.ref, a.* FROM asked JOIN artifact_identities a ON a.external_id = asked.ref",
        (json.dumps(sorted(references)),),
    ).fetchall()
    for row in rows:
        if (file := artifact_file(row)) and "://" not in file:
            files[row["ref"]].add(tool_path(file, config.WORKSPACE))
    for reference in references:
        if "/" in reference and "://" not in reference:
            files[reference].add(tool_path(reference, config.WORKSPACE))
    return files
