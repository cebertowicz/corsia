"""The workspace history's one record step (C11).

:func:`record` commits saves in order under the history lock, each preceded by an outside version
(``Reason: unrecorded``, by an unknown editor) when the bytes it replaced are not what history holds.
Every save runs it before answering (:func:`infra.guidance_git.save_with_history`), guidance and
documents alike, so nothing sits between a save's write and its commit.
"""

from __future__ import annotations

import hashlib
import os
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from uuid import uuid4

from loguru import logger

from core.document_history_paths import is_history_text
from core.workspace_scaffolding import atomic_rename_noreplace
from infra.guidance_cas import stale_result
from infra.guidance_history_paths import keep_copy, read_regular, write_bytes
from infra.guidance_messages import REASON_PREFIX, UNRECORDED_REASON
from infra.guidance_save_types import KnownHead, _Commit
from infra.guidance_states import GitFault


@dataclass(frozen=True)
class Version:
    """One save to record: each path's replaced bytes and new bytes (None: absent or deleted), who
    saved it, its commit message, and the kind (``guidance`` or ``document``) its outside version names."""

    files: dict[str, tuple[bytes | None, bytes | None]]
    author: str
    message: str
    kind: str


def write_checked(writes: dict[Path, bytes | None], expected, write: Callable[[Path, bytes], object]):
    """Write ``writes`` (None deletes) unless a file changed since the caller read it; the stale result,
    or each path's replaced bytes. The check runs right before the write, wherever the write runs."""
    if (stale := stale_result(expected, read_bytes=read_regular)) is not None:
        return stale
    prior = {path: read_regular(path) for path in writes}
    for path, data in writes.items():
        path.unlink(missing_ok=True) if data is None else write(path, data)
    return prior


def drop_copies(copies: dict[Path, Path | None]) -> None:
    """Remove copies the save no longer needs: it is recorded, their files hold the old bytes again, or it wrote
    no file, so anything that differs from a copy is someone else's change."""
    for copy in filter(None, copies.values()):
        try:
            copy.unlink(missing_ok=True)
        except OSError:
            logger.opt(exception=True).warning("a guidance save left its copy {} behind", copy)


def write_whole(writes: dict[Path, bytes | None], expected, copies: dict[Path, Path | None]):
    """:func:`write_checked` for guidance bytes, where a failure leaves every file as it was.

    Files are written in place, so each keeps all the system holds with it, once a copy of every old one is
    on disk, in ``copies``. A delete moves the file aside into it. A stale save touches nothing. The caller
    drops the copies once the save is recorded; until then one may be the only place its bytes are."""
    if (stale := stale_result(expected, read_bytes=read_regular)) is not None:
        return stale
    try:
        for path, data in writes.items():
            if data is not None:
                copies[path] = keep_copy(path)
        stale = stale_result(expected, read_bytes=read_regular)
        prior = {path: read_regular(path) for path in writes} if stale is None else {}
    except Exception:
        drop_copies(copies)  # no file is written yet
        raise
    if stale is not None:
        drop_copies(copies)
        return stale
    for path, data in writes.items():
        try:
            if data is not None:
                write_bytes(path, data)
            elif prior[path] is not None:
                copies[path] = _move_aside(path)
        except Exception:
            undo(prior, writes, copies, path)
            raise
    return prior


def _move_aside(path: Path) -> Path | None:
    """Where a file being deleted went; None when something else removed it first, which is as good as deleted."""
    aside = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        os.replace(path, aside)
    except FileNotFoundError:
        return None
    return aside


def undo(prior: dict[Path, bytes | None], writes: dict[Path, bytes | None], copies: dict[Path, Path | None],
         failed: Path | None = None) -> Exception | None:
    """Give every file :func:`write_whole` changed its old state back; ``failed`` is the one whose write failed.

    A copy goes only once its file holds the old bytes again. A file changed since by someone else keeps
    their change. One that can't be put back is logged and stops no other; returns the first such failure."""
    first: Exception | None = None
    for path, old in prior.items():
        copy = copies.get(path)
        try:
            if _put_back_one(path, old, writes[path], copy, path == failed):
                drop_copies({path: copy})
            elif copy is not None:
                logger.warning("{} changed during a failed guidance save; copy of its old content: {}", path, copy)
        except _OtherLinksDiffer as exc:  # its copy took its place, so there is none to name
            first = first or exc
            logger.error("a failed guidance save: {}", exc)
        except Exception as exc:
            first = first or exc
            # Asks the disk nothing: a second fault here would leave the files after this one as they are.
            logger.opt(exception=True).error("a failed guidance save could not fully put {} back; its old content was copied to: {}",
                                             path, copy)
    return first


def _put_back_one(path: Path, old: bytes | None, new: bytes | None, copy: Path | None, failed: bool) -> bool:
    """Whether ``path`` holds its old state again; False when it holds someone else's change, which stays."""
    now = read_regular(path)
    if now == old:
        return True
    if now != new and not failed:
        return False
    if old is None:
        path.unlink(missing_ok=True)
    elif new is not None:
        _write_back(path, old, copy)
    elif copy is None:  # something other than this save removed it
        return False
    else:
        try:
            atomic_rename_noreplace(copy, path)
        except FileExistsError:
            return False
    return True


class _OtherLinksDiffer(OSError):
    """A file has its old bytes back, but in a new file its other hard links don't point to."""


def _write_back(path: Path, old: bytes, copy: Path | None) -> None:
    """Write a file's old bytes into it or, when that fails too, put the copy beside it in its place.

    A copy kept elsewhere is never moved: it has other permissions, and stays where it is."""
    try:
        path.write_bytes(old)
    except Exception as exc:
        if copy is None or copy.parent != path.parent or read_regular(copy) != old:
            raise
        linked = path.stat().st_nlink > 1
        os.replace(copy, path)
        if linked:
            raise _OtherLinksDiffer(f"{path} has its old content back, but its other hard links do not") from exc


def put_back(prior: dict[Path, bytes | None], writes: dict[Path, bytes | None]) -> None:
    """Undo a caller's own write whose version was not recorded, wherever the file still holds what it wrote."""
    for path, old in prior.items():
        if read_regular(path) == writes[path]:
            write_bytes(path, old) if old is not None else path.unlink(missing_ok=True)


def record(repo: Path, versions: list[Version], git_dir: Path) -> tuple[list[_Commit | None], list[str], Exception | None]:
    """Under the history lock: commit ``versions`` in order, stopping at the first fault. Each landed
    version's commit (None: nothing changed), the lines to show, and the fault that stopped it."""
    from infra.guidance_git import _commit

    landed: list[_Commit | None] = []
    lines: list[str] = []
    try:
        known, blobs, blob_id = _read_head(repo, sorted({rel for version in versions for rel in version.files}), git_dir)
        for version in versions:
            if not version.files:  # every file it saved is one history keeps out
                landed.append(None)
                continue
            # Bytes it replaced that history lacks came from outside CORSIA and are kept first, under no
            # one's name, whatever the save writes over them.
            outside = {rel: prior for rel, (prior, _data) in version.files.items() if blob_id(prior) != blobs.get(rel)}
            if outside:
                lines += _sweep(repo, outside, version.kind, known)
                blobs.update({rel: blob_id(prior) for rel, prior in outside.items()})
            files = {rel: data for rel, (_prior, data) in version.files.items()}
            landed.append(_commit(repo, files, version.message, version.author, known=known))
            blobs.update({rel: blob_id(data) for rel, data in files.items()})
    except Exception as exc:  # the caller decides what an unrecorded save means
        return landed, lines, exc
    return landed, lines, None


def sweep(repo: Path, rels: list[str], kind: str) -> list[str]:
    """Commit outside edits at ``rels`` from disk in one commit by an unknown editor, leaving out any
    whose bytes are no longer history text. The bytes checked here are the bytes committed."""
    files = {rel: data for rel in rels if is_history_text(data := read_regular(repo / rel))}
    return _sweep(repo, files, kind) if files else []


def _sweep(repo: Path, files: dict[str, bytes | None], kind: str, known: KnownHead | None = None) -> list[str]:
    """Commit ``files`` as one outside version: nothing records who made them, and the last CORSIA
    writer did not write these bytes."""
    from infra.guidance_git import _OUTSIDE, _commit

    names = sorted(files)
    shown = ", ".join(names[:12]) + (f" and {len(names) - 12} more" if len(names) > 12 else "")
    message = f"{kind} sweep: {shown}\n\n{REASON_PREFIX}{UNRECORDED_REASON}\nScope: sweep"
    done = _commit(repo, {rel: files[rel] for rel in names}, message, _OUTSIDE, repair_unchanged=False, known=known)
    if done is None:
        return []
    return ([f"Swept and committed {shown} as {done.sha[:7]} with Reason: unrecorded."] if done.changed else []) + done.unsynced_line()


def _read_head(repo: Path, rels: list[str], git_dir: Path):
    """One ``rev-parse`` for the repository, its object format, HEAD and HEAD's tree, and one ``ls-tree``
    for the files' modes and blobs (an unborn HEAD has none); with the blob-id function for that format.

    Modes and blobs are kept under the path that was asked for. Git on macOS prints its own composed form of a
    name the disk may hold decomposed. That form is not always NFC, so a name nobody asked for answers the path
    with the same NFC. Where Git keeps such names apart, as on Linux, every name it prints was asked for."""
    from infra.guidance_git import _git

    lines = _git(repo, "rev-parse", "--show-toplevel", "--show-object-format", "HEAD", "HEAD^{tree}",
                 ok=(0, 128)).splitlines()
    if len(lines) < 2 or Path(lines[0]).resolve(strict=False) != repo.resolve(strict=False):
        raise GitFault("the workspace Git directory resolves elsewhere")
    born = len(lines) == 4 and all(c in "0123456789abcdef" for c in lines[2])
    known = KnownHead(git_dir, lines[2] if born else None, lines[3] if born else None, {})
    blobs: dict[str, str] = {}
    if born and rels:
        asked, by_nfc = set(rels), {unicodedata.normalize("NFC", rel): rel for rel in rels}
        raw = _git(repo, "ls-tree", "-z", "HEAD", "--", *(f":(literal){rel}" for rel in rels))
        for entry in filter(None, raw.split("\0")):
            metadata, name = entry.split("\t", 1)
            mode, kind, blob = metadata.split()
            if kind == "blob":
                rel = name if name in asked else by_nfc.get(unicodedata.normalize("NFC", name), name)
                known.modes[rel], blobs[rel] = mode, blob
    digest = hashlib.sha256 if lines[1] == "sha256" else hashlib.sha1

    def blob_id(data: bytes | None) -> str | None:
        """The object id Git gives ``data`` as a blob (None for no file), computed here, not by ``hash-object``."""
        return None if data is None else digest(b"blob %d\0" % len(data) + data).hexdigest()
    return known, blobs, blob_id
