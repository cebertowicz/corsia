"""Prepare immutable copies of an approved document and its pictures before a write."""

from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass
from pathlib import Path

from markdown_it import MarkdownIt

from doceditor.doc_images import resolve_image_path
from doceditor.document_scope import ProjectNotFound, path_write_allowed, scope_roots


copy_lock = threading.Lock()


@dataclass
class PreparedCopies:
    doc_sha256: str | None
    copy_path: str | None
    images: list[dict]
    created: list[Path]
    contents: dict[Path, bytes]
    #: Why the page has no copy; ``copy_path`` is None then.
    not_kept: str | None = None

    def restore_missing(self) -> None:
        """Restore copies reused before a competing cleanup committed."""
        with copy_lock:
            for path, raw in self.contents.items():
                if not path.exists():
                    _copy(path.parent, raw, path.suffix, [], {})

    def discard(self) -> None:
        """Remove copies created by a write that rolled back."""
        from infra.database import get_db

        db = get_db()
        try:
            _discard_created(self.created, db)
        finally:
            db.close()


def _discard_created(paths: list[Path], db) -> None:
    """Retain a newly created copy if another committed approval now shares it."""
    from plans.approval_records import _delete_unreferenced

    _delete_unreferenced(db, [str(path) for path in paths])


def _copy(root: Path, raw: bytes, suffix: str, created: list[Path], contents: dict[Path, bytes]) -> Path:
    """Keep ``raw`` under ``root``, named by its hash, and return the copy's path."""
    digest = hashlib.sha256(raw).hexdigest()
    root.mkdir(parents=True, exist_ok=True)
    path = root / (digest[:16] + suffix)
    try:
        dest = path.open("xb")
    except FileExistsError:
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("approved version damaged")
    else:
        try:
            with dest:
                dest.write(raw)
            path.chmod(0o444)
        except OSError:
            # A part-written file would sit under a hash it doesn't match, and later copies would call it damaged.
            path.unlink(missing_ok=True)
            raise
        created.append(path)
    contents[path] = raw
    return path


def _images(text: str) -> list[str]:
    if "![" not in text:  # every markdown picture has it; parsing a large document takes seconds
        return []
    parser = MarkdownIt("commonmark").enable("table")
    urls: list[str] = []
    for block in parser.parse(text):
        for child in block.children or []:
            if child.type == "image":
                urls.append(str(child.attrGet("src") or ""))
    return urls


def prepare_bar(artifact_id: str, expected_sha256: str | None, *, db) -> PreparedCopies | None:
    """Prepare a document approval from its server snapshot, checked against the bar's hash when it sent one."""
    from doceditor.live_tools import find_live
    from plans.approved_versions import _project_id

    row = db.execute("SELECT type,path,external_id FROM artifact_identities WHERE id=?", (artifact_id,)).fetchone()
    if row is None or row["type"] != "document":
        return None
    from doceditor.review_bar import AnswerRefused

    path = Path(row["path"] or row["external_id"])
    entry = find_live(path)
    try:
        raw = entry.live.snapshot[0].encode("utf-8") if entry is not None else path.read_bytes()
    except OSError as exc:
        return PreparedCopies(None, None, [], [], {}, not_kept=str(exc))
    # No hash: the bar showed no text, so there is nothing to differ from and the server's bytes are kept.
    if expected_sha256 is not None:
        # The bar hashes the text the document opened as, which reads bytes that aren't UTF-8 as U+FFFD.
        shown = raw.decode("utf-8", errors="replace").encode("utf-8")
        if hashlib.sha256(shown).hexdigest() != expected_sha256:
            raise AnswerRefused("ask_stale", "The document is still changing. Try again in a moment.",
                                cause="document_changed")
    return prepare(path, raw, _project_id(artifact_id, db), db=db)


def prepare_save(path: Path, raw: bytes, *, db) -> PreparedCopies | None:
    """Prepare a new version only when this document already has an approval."""
    from registry import service
    from plans.approved_versions import _project_id

    artifact = service.resolve_file_identity(str(path), db=db)
    if artifact is None or db.execute(
        "SELECT 1 FROM artifact_approvals WHERE artifact_id=? LIMIT 1", (artifact["id"],)
    ).fetchone() is None:
        return None
    return prepare(path, raw, _project_id(artifact["id"], db), db=db)


def prepare(path: Path, raw: bytes, project_id: str | None, *, db) -> PreparedCopies:
    """Copy server bytes and images. What can't be copied is recorded with its reason, never refused."""
    no_folder = "document scope has no planning folder"
    try:
        _, roots = scope_roots(project_id, db)
    except (ProjectNotFound, OSError, RuntimeError, ValueError) as exc:
        roots, no_folder = [], str(exc)
    target = roots[-1] / ".corsia" / "approved" if roots else None
    created: list[Path] = []
    contents: dict[Path, bytes] = {}

    def keep(data: bytes, suffix: str) -> Path:
        if target is None:
            raise ValueError(no_folder)
        return _copy(target, data, suffix, created, contents)

    try:
        page = not_kept = None
        try:
            page = str(keep(raw, path.suffix))
        except (OSError, ValueError) as exc:
            not_kept = str(exc)
        images: list[dict] = []
        for url in _images(raw.decode("utf-8", errors="replace")):
            original = url
            try:
                resolved = resolve_image_path(str(path), url)
                if resolved is None:
                    raise ValueError("remote or invalid image address")
                image = Path(resolved).resolve()
                original = str(image)
                if not path_write_allowed(image, roots):
                    raise ValueError("image outside document scope")
                kept = keep(image.read_bytes(), image.suffix)
                images.append({"path": original, "sha256": hashlib.sha256(contents[kept]).hexdigest(),
                               "copy_path": str(kept)})
            except (OSError, RuntimeError, ValueError) as exc:  # a link that loops is a RuntimeError
                images.append({"path": original, "not_kept": str(exc)})
        return PreparedCopies(hashlib.sha256(raw).hexdigest(), page, images, created, contents, not_kept)
    except Exception:
        _discard_created(created, db)
        raise
