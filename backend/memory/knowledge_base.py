"""Filesystem-based searchable agent memory."""

from __future__ import annotations

import re
import subprocess
import threading
import uuid
from infra.time import utc_now_iso
from pathlib import Path
from typing import Any

from loguru import logger

from host_access.credential_sanitizer import sanitize_credential_text
from infra.config import WORKSPACE

VALID_CATEGORIES = {"facts", "entities", "decisions", "preferences"}
KB_ROOT = WORKSPACE / "memory" / "kb"
_SAVING = threading.Lock()  # one save at a time, so two of one entry can't mix
FOLDER_CLOSED = (
    "The knowledge folder is behind a link to a place these tools can't use, so no entry was read or saved. "
    "Move the folder itself back into the workspace, at memory/kb, and they will work again."
)


def _opened(paths: list[Path], thread_id: str | None, *, for_write: bool = False) -> dict[Path, Path]:
    """The ``paths`` this thread's own file tools could open, each with the file it leads to.

    Judged from the workspace down, so a knowledge folder that is itself a link is judged too.
    """
    from core.context_links import judged_targets
    from infra.project_repo_policy import list_registered_repo_policies
    from tools.sandbox_config import is_path_allowed

    workspace = KB_ROOT.parents[1]
    judged = judged_targets(paths, root=workspace, thread_id=thread_id, db=None, for_write=for_write)
    opened = {path: target for path, target in judged.items() if target is not None}
    real_workspace = workspace.resolve(strict=False)
    outside = {
        path: target if target.is_dir() else target.parent
        for path, target in opened.items() if not target.is_relative_to(real_workspace)
    }
    policies = list_registered_repo_policies() if outside else []  # read once, however many folders there are
    refused = {
        folder for folder in set(outside.values())
        if not is_path_allowed(folder, for_write=for_write, policies=policies)
    }
    return {path: target for path, target in opened.items() if outside.get(path) not in refused}


def _require_folder(opened: dict[Path, Path]) -> Path:
    """Where the knowledge folder is, or a ValueError when it is closed or a link takes it out of the workspace."""
    target = opened.get(KB_ROOT)
    if target is None or not target.is_relative_to(KB_ROOT.parents[1].resolve(strict=False)):
        raise ValueError(FOLDER_CLOSED)
    return target


def _search_root(category: str | None, thread_id: str | None) -> tuple[Path, Path] | None:
    """The folder to read and where it leads, or None when it is missing or closed to this thread."""
    folder = KB_ROOT / category if category else KB_ROOT
    opened = _opened([KB_ROOT, folder], thread_id)
    _require_folder(opened)
    target = opened.get(folder)
    return (folder, target) if target is not None and target.exists() else None


def _read(target: Path) -> str:
    """The text of a judged file. A link put there since is refused, not followed."""
    from tools.filesystem_effects import open_bound_text

    with open_bound_text(target) as (handle, _):
        return handle.read()


def _slugify(text: str) -> str:
    """Convert a title to a filesystem-safe slug."""
    slug = text.lower().strip()
    slug = re.sub(r"[^\w\s-]", "", slug)
    slug = re.sub(r"[\s_-]+", "-", slug)
    slug = slug.strip("-")
    return slug[:80] or "entry"


def _normalize_frontmatter_meta(meta: dict[str, Any]) -> dict[str, Any]:
    for key in ("created_at", "updated_at"):
        if key in meta and not isinstance(meta[key], str):
            meta[key] = str(meta[key])
    tags = meta.get("tags", [])
    if isinstance(tags, list):
        meta["tags"] = [str(tag) for tag in tags]
    elif tags:
        meta["tags"] = [str(tags)]
    else:
        meta["tags"] = []
    return meta


def _parse_frontmatter_fallback(content: str) -> tuple[dict[str, Any], str]:
    if not content.startswith("---\n"):
        return {}, content
    marker = "\n---\n"
    end = content.find(marker, 4)
    if end == -1:
        return {}, content
    meta: dict[str, Any] = {}
    for line in content[4:end].splitlines():
        if ":" not in line:
            continue
        key, raw = line.split(":", 1)
        key = key.strip()
        value = raw.strip()
        if value.startswith("[") and value.endswith("]"):
            meta[key] = [
                part.strip().strip("\"'")
                for part in value[1:-1].split(",")
                if part.strip()
            ]
        else:
            meta[key] = value.strip("\"'")
    body = content[end + len(marker):]
    return _normalize_frontmatter_meta(meta), body.strip()


def _parse_frontmatter(content: str) -> tuple[dict[str, Any], str]:
    """Parse YAML frontmatter from a knowledge entry."""
    try:
        import frontmatter
        post = frontmatter.loads(content)
        return _normalize_frontmatter_meta(dict(post.metadata)), post.content.strip()
    except ModuleNotFoundError:
        return _parse_frontmatter_fallback(content)
    except Exception:
        return {}, content


def entry_target(title: str, category: str, thread_id: str | None) -> Path:
    """The file this entry is saved in, or a ValueError that says how else to save it. Creates nothing."""
    if category not in VALID_CATEGORIES:
        raise ValueError(f"Invalid category '{category}'. Must be one of: {', '.join(sorted(VALID_CATEGORIES))}")
    folder = KB_ROOT / category
    file_path = folder / f"{_slugify(title)}.md"
    opened = _opened([KB_ROOT, folder, file_path], thread_id, for_write=True)
    root = _require_folder(opened)
    if folder not in opened or not opened[folder].is_relative_to(root):
        raise ValueError(
            f"The '{category}' folder is a link that leads out of the knowledge folder, so nothing was saved. "
            "Save under another category, or write the file where the link leads with the file tools."
        )
    target = opened.get(file_path)
    if target is None or not target.is_relative_to(root):
        raise ValueError(
            "This entry is a link that leads out of the knowledge folder, so nothing was saved. "
            "Edit the file it leads to with the file tools, or save under another title."
        )
    if target.is_file() and target.stat().st_nlink > 1:
        raise ValueError(
            "This entry's file has a second name elsewhere (a hard link), and saving would change it there too, "
            "so nothing was saved. Save under another title."
        )
    return target


def write_entry(
    title: str,
    body: str,
    category: str,
    tags: list[str] | None = None,
    target: Path | None = None,
) -> dict[str, str]:
    """Write a knowledge entry to ``target``, from ``entry_target``. Without one, no link is followed."""
    from tools.filesystem_effects import write_bound_bytes

    # Read and written where it was judged; a link put there since is refused, not followed.
    target = target or entry_target(title, category, None)

    tags = [str(tag) for tag in (tags or [])]
    now = utc_now_iso()
    entry_id = str(uuid.uuid4())[:8]
    slug = _slugify(title)
    file_path = KB_ROOT / category / f"{slug}.md"

    with _SAVING:
        action = "created"
        created_at = now
        try:
            existing_content = _read(target)
        except FileNotFoundError:
            pass
        else:
            existing_meta, _ = _parse_frontmatter(existing_content)
            entry_id = existing_meta.get("id", entry_id)
            created_at = existing_meta.get("created_at", now)
            action = "updated"

        tag_str = ", ".join(tags) if tags else ""
        frontmatter = (
            f"---\n"
            f"id: {entry_id}\n"
            f"category: {category}\n"
            f"tags: [{tag_str}]\n"
            f"created_at: {created_at}\n"
            f"updated_at: {now}\n"
            f"---\n\n"
        )

        if action == "updated":
            from doceditor.comment_snapshots import adopt_before_write
            adopt_before_write(target, before=existing_content)
        write_bound_bytes(target, (frontmatter + f"# {title}\n\n{body}\n").encode("utf-8"))
    logger.debug("Knowledge entry {} ({}): {}", action, category, file_path.name)

    return {
        "id": entry_id,
        "path": str(file_path),
        "category": category,
        "action": action,
    }


def search_entries(
    query: str,
    category: str | None = None,
    limit: int = 10,
    thread_id: str | None = None,
) -> list[dict[str, Any]]:
    """Search by keyword the knowledge entries ``thread_id`` could open itself."""
    root = _search_root(category, thread_id)
    if root is None:
        return []

    results = _search_ripgrep(query, root, limit, thread_id)
    if results is None:
        results = _search_python(query, root, limit, thread_id)

    return results


def _search_ripgrep(
    query: str, root: tuple[Path, Path], limit: int, thread_id: str | None,
) -> list[dict[str, Any]] | None:
    """Search using ripgrep. Returns None if this install has none."""
    from tools.ripgrep_program import ripgrep_command, ripgrep_program

    if ripgrep_program() is None:
        return None
    folder, target = root
    try:
        proc = subprocess.run(
            [*ripgrep_command(), "--ignore-case", "--with-filename", "--line-number", "--null",
             # As _search_python: the query is text, README.md is no entry, and what Git ignores is still searched.
             "--max-count=5", "--glob=*.md", "--glob=!README.md", "--no-ignore",
             "--fixed-strings", "-e", query, "--", str(target)],
            capture_output=True, timeout=10,
        )
        if proc.returncode not in (0, 1):  # 1 = no matches (not an error)
            return None

        # ripgrep only says which files to read. What is shown comes from the judged file's own text.
        matched: dict[str, None] = {}
        # A name or a line can hold any character, so only the NUL after a name and the newline after a line count.
        for line in proc.stdout.decode("utf-8", "surrogateescape").split("\n"):
            filepath, _, numbered = line.partition("\0")
            if not Path(filepath).is_relative_to(target):
                continue
            if _shown_lines(numbered.partition(":")[2]):
                matched[filepath] = None

        results = []
        # Judged by the path in the knowledge folder, which is the one that shows a linked folder.
        found = [folder / Path(filepath).relative_to(target) for filepath in matched]
        pattern = re.compile(re.escape(query), re.IGNORECASE)
        for path, file in _opened(found, thread_id).items():
            content = _read_entry(path, file)
            # ripgrep may have read through a link put there since, so the judged file must match too.
            if content is None or not _matching_lines(content, pattern):
                continue
            entry = _entry_meta(path, content)
            lines = _matching_lines(_hidden(content), pattern)
            entry["snippet"] = " … ".join([line for line in lines if not line.startswith("#")][:2])
            results.append(entry)
            if len(results) >= limit:
                break

        return results

    except subprocess.TimeoutExpired:
        return None


def _search_python(
    query: str, root: tuple[Path, Path], limit: int, thread_id: str | None,
) -> list[dict[str, Any]]:
    """Pure-Python fallback search."""
    pattern = re.compile(re.escape(query), re.IGNORECASE)
    results = []

    for md_file, file in _entry_files(root, thread_id).items():
        content = _read_entry(md_file, file)
        if content is None or pattern.search(content) is None:
            continue

        entry = _entry_meta(md_file, content)
        shown = _hidden(content)
        m = pattern.search(shown)
        entry["snippet"] = "…" + shown[max(0, m.start() - 60):m.end() + 60].strip() + "…" if m else ""
        results.append(entry)
        if len(results) >= limit:
            break

    return results


def _hidden(content: str) -> str:
    """An entry's whole text with saved passwords and keys hidden, or nothing when that fails."""
    try:
        return sanitize_credential_text(content)
    except Exception as e:
        logger.warning(f"KB entry shown without a snippet: {type(e).__name__}")  # its text can hold the entry's
        return ""


def _shown_lines(text: str) -> list[str]:
    """The lines of ``text`` a search may show: not blank, and not an entry's own header."""
    lines = (line.strip() for line in text.splitlines())
    return [
        line for line in lines
        if line and line != "---" and not re.match(r"(id|category|created_at|updated_at):", line)
    ]


def _matching_lines(text: str, pattern: re.Pattern[str]) -> list[str]:
    """What a search may show of the lines that match. As in ripgrep, only a newline ends a line."""
    matching = (line for line in text.removeprefix("\ufeff").split("\n") if pattern.search(line))
    return [shown for line in matching for shown in _shown_lines(line)]


def _entry_files(root: tuple[Path, Path], thread_id: str | None) -> dict[Path, Path]:
    """Every entry under ``root`` this thread could open, each with the file it leads to."""
    folder, target = root
    names = [path.relative_to(target) for path in target.rglob("*.md") if path.name != "README.md"]
    return _opened([folder / name for name in sorted(names)], thread_id)


def _read_entry(file_path: Path, target: Path) -> str | None:
    """The text of the entry at ``file_path``, read where it was judged to lead; None when it can't be read."""
    try:
        return _read(target)
    except (OSError, UnicodeDecodeError) as e:
        logger.warning(f"KB entry load failed for {file_path}: {type(e).__name__}")  # its text can name the target
        return None


def _entry_meta(file_path: Path, content: str) -> dict[str, Any]:
    """What a search or list shows of the entry at ``file_path``, from its text."""
    meta, body = _parse_frontmatter(content)

    title_match = re.search(r"^#\s+(.+)$", body, re.MULTILINE)
    title = title_match.group(1).strip() if title_match else file_path.stem

    category = file_path.parent.name
    if category not in VALID_CATEGORIES:
        category = meta.get("category", "facts")

    return {
        "id": meta.get("id", ""),
        "title": title,
        "category": category,
        "tags": meta.get("tags", []),
        "path": str(file_path),
        "created_at": meta.get("created_at", ""),
        "updated_at": meta.get("updated_at", ""),
        "snippet": "",
    }


def list_entries(category: str | None = None, thread_id: str | None = None) -> list[dict[str, Any]]:
    """List the knowledge entries ``thread_id`` could open itself, optionally filtered by category."""
    root = _search_root(category, thread_id)
    if root is None:
        return []

    results = []
    for md_file, file in _entry_files(root, thread_id).items():
        content = _read_entry(md_file, file)
        if content is not None:
            results.append(_entry_meta(md_file, content))

    return results


def get_recent_entries(limit: int = 5) -> list[dict[str, Any]]:
    """Get the most recently updated entries across all categories, with body content."""
    all_entries = list_entries()
    all_entries.sort(key=lambda e: e.get("updated_at", ""), reverse=True)
    recent = all_entries[:limit]

    for entry in recent:
        try:
            content = Path(entry["path"]).read_text(encoding="utf-8")
            _, body = _parse_frontmatter(content)
            body_lines = body.splitlines()
            if body_lines and body_lines[0].startswith("# "):
                body_lines = body_lines[1:]
            entry["body"] = "\n".join(body_lines).strip()
        except OSError:
            entry["body"] = ""

    return recent
