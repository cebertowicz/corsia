"""Which linked instruction files one agent's context may load.

CORSIA reads context and skill files itself, so a link is followed with the server's
access, not the agent's. A linked file therefore loads only when the agent's own file
tools would open what it points at: the project fence and the protected paths they use.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from core.effective_context import ContextSourceEntry

LEFT_OUT = "links to a file this agent can't open"
NOT_WRITABLE = "links to a file this agent can't change"


def _closed(written: Path, target: Path, fence, for_write: bool) -> bool:
    """Whether ``written`` leads into a place closed to the agent that it isn't already in."""
    from tools.host_path_policy import ordinary_host_path_denial
    from tools.sandbox_config import check_repo_write_path

    if root := fence.matching_root(target):
        # A saved path the person attached straight from that folder is their choice.
        return not any(written.is_relative_to(form) for form in root.forms)
    if ordinary_host_path_denial(target, for_write=for_write, fence=fence) is not None:
        return True
    return for_write and check_repo_write_path(target) is not None


def judged_targets(
    paths: Iterable[Path], *, root: Path, thread_id: str | None, db, for_write: bool = False,
) -> dict[Path, Path | None]:
    """Where each path leads, or None when a link takes it to a file ``thread_id`` can't open.

    A caller that saves writes to the path given back, so a link changed since it was judged
    is not followed. ``for_write`` asks about a file CORSIA saves for the agent: one its own
    tools may read but not change, a managed folder or a protected checkout, is then closed too.

    ``root`` is the scope folder holding them; its own location may be spelled through a
    link. The fence is computed only when some path is a link. No thread opens no link.
    """
    real_root = root.resolve(strict=False)
    links: dict[Path, tuple[Path, Path]] = {}
    judged: dict[Path, Path | None] = {}
    for path in paths:
        written = real_root / path.relative_to(root) if path.is_relative_to(root) else path
        try:
            target = path.resolve(strict=False)
        except RuntimeError:  # Python before 3.13 raises on a link loop, which nobody can open
            judged[path] = None
            continue
        judged[path] = target
        if target != written:
            links[path] = (written, target)
    if not links:
        return judged
    if thread_id is None:
        return judged | dict.fromkeys(links)
    from tools.project_fence import fence_for_thread

    fence = fence_for_thread(thread_id, db=db)
    return judged | {path: None for path, pair in links.items() if _closed(*pair, fence, for_write)}


def closed_links(
    paths: Iterable[Path], *, root: Path, thread_id: str | None, db, for_write: bool = False,
) -> set[Path]:
    """The ``paths`` ``judged_targets`` closes to this agent. No thread is the person: none."""
    if thread_id is None:
        return set()
    judged = judged_targets(paths, root=root, thread_id=thread_id, db=db, for_write=for_write)
    return {path for path, target in judged.items() if target is None}


def left_out_source(
    link: Path, *, source_id: str, origin_section: str, label: str, metadata: dict,
) -> ContextSourceEntry:
    """The omitted row for a closed link: it names the link, never what it points at."""
    return ContextSourceEntry(
        source_id=source_id,
        origin_section=origin_section,
        label=label,
        stable_reference=str(link),
        freshness="unavailable",
        inclusion="omitted",
        reason=LEFT_OUT,
        owner_surface="document-viewer",
        prompt_content=None,
        metadata={**metadata, "path": str(link)},
    )
