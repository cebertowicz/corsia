"""Reference cards for registered artifacts and existing scoped files named in text.

The client link resolver and these card paths share decoding and normalization
vectors in ``testdata/link-target-vectors.json``. Their allowed roots differ: the
client opens workspace links, while cards can also refer to scoped files.
Relative card paths use the explicit workspace origin when supplied, otherwise
the inherited first-scoped-root fallback. A relative path with no file there is
tried once more from ``fallback_origin`` (a project thread's workspace root), so
a path written from either root names the same file; the scope check is unchanged.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from urllib.parse import unquote

from registry.chat_cards import file_card, reference_card
from registry import service as registry_service
from registry.path_access import FileLookup, lookup_file

_FENCE = re.compile(r"^(```|~~~).*?^\1", re.MULTILINE | re.DOTALL)
_MARKDOWN_LINK = re.compile(r"\[[^\]\n]*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
# File paths in prose or inline code; URLs are masked before this scan.
_BARE_PATH = re.compile(r"(?<![\w/.:~%-])((?:/|(?:\.{1,2}/))?(?:[\w@%+=,.~-]+/)*[\w@%+=,~-][\w@%+=,.~-]*\.[A-Za-z0-9]{1,8})(?![\w/])")
# A URL: a scheme from its first letter, "://", and the token after it. Each attempt starts
# only where a run of scheme characters starts, so a long run is read once, not once per
# character; the run's leading digits and signs stay visible to the bare-path scan.
_URL = re.compile(r"(?<![a-z\d+.-])([\d+.-]*)([a-z][a-z\d+.-]*://[^\s<>()]+)", re.IGNORECASE)
_BAD_ESCAPE = re.compile(r"%(?![0-9a-fA-F]{2})")
_SCHEME = re.compile(r"^[a-z][a-z\d+.-]*:", re.IGNORECASE)
# ``file.md:12`` or ``file.md:12:3``, a place in a file as agents cite it, names that file.
_LINE_SUFFIX = re.compile(r"^(.+\.[A-Za-z0-9]{1,8}):\d+(?::\d+)?$")


def link_target_path(href: str) -> str | None:
    """The path part of a link target, decoded, or None when it has none or is malformed."""
    without_query = re.split(r"[?#]", href, maxsplit=1)[0]
    if not without_query or _BAD_ESCAPE.search(without_query):
        return None
    try:
        return _LINE_SUFFIX.sub(r"\1", unquote(without_query, errors="strict"))
    except UnicodeDecodeError:
        return None


def normalize_path(root: str, target: str) -> str | None:
    """``target`` resolved under ``root`` without leaving it, or None."""
    root_parts = [part for part in root.split("/") if part]
    parts = [] if target.startswith("/") else list(root_parts)
    for part in target.split("/"):
        if not part or part == ".":
            continue
        if part == "..":
            if len(parts) <= len(root_parts):
                return None
            parts.pop()
            continue
        parts.append(part)
    resolved = "/" + "/".join(parts)
    return resolved if resolved == root or resolved.startswith(root + "/") else None


def workspace_path(href: str, roots: Sequence[str], origin: str | None = None) -> str | None:
    """Resolve under a scoped root, using the workspace origin or first root for relative paths."""
    target = link_target_path(href)
    if not target or not roots:
        return None
    if target.startswith("/"):
        root = next((r for r in roots if target == r or target.startswith(r + "/")), None)
        return normalize_path(root, target) if root else None
    return normalize_path(origin or roots[0], target)


def _names_file(target: str) -> bool:
    """No scheme, or a dotted one that is really a file cited at a line (``a.md:12``)."""
    scheme = _SCHEME.match(target)
    if not scheme:
        return True
    path = re.split(r"[?#]", target, maxsplit=1)[0]
    return "." in scheme.group() and bool(_LINE_SUFFIX.match(path))


def _mask_urls(body: str) -> str:
    """Blank every URL out of ``body``, keeping every other character where it was."""
    return _URL.sub(lambda m: m.group(1) + " " * len(m.group(2)), body)


def targets(text: str) -> list[str]:
    """Link targets and bare paths outside fenced code, in the order text names them."""
    body = _FENCE.sub("", text or "")
    found: list[tuple[int, str]] = [(m.start(), m.group(1)) for m in _MARKDOWN_LINK.finditer(body)]
    bare_body = _mask_urls(_MARKDOWN_LINK.sub(lambda m: " " * len(m.group()), body))
    found += [(m.start(), m.group(1)) for m in _BARE_PATH.finditer(bare_body)]
    ordered: list[str] = []
    seen: set[str] = set()
    for _pos, target in sorted(found):
        if _names_file(target) and target not in seen:
            seen.add(target)
            ordered.append(target)
    return ordered


def reference_cards(
    db, text: str, bases: Sequence[Path], user_id: str, *, covered: Mapping[str, Collection[str]] | None = None,
    lookup_memo: dict[str, FileLookup] | None = None, origin: Path | None = None,
    fallback_origin: Path | None = None, strict: bool = False,
) -> list[dict]:
    """Cards for accessible files ``text`` names.

    A relative path resolves from ``origin`` first; only when no file is there is it
    tried from ``fallback_origin``, so a path present under both names the origin's file.

    ``covered`` maps an artifact id to the holds whose ask card covers it: the card is
    kept and marked ``covered_by_ask``, so the client shows it only when none of those
    ask cards is on screen. The server never drops the reviewed document.
    """
    roots = [str(base) for base in bases]
    lookups = lookup_memo if lookup_memo is not None else {}
    cards: list[dict] = []
    seen_paths: set[str] = set()
    seen_ids: set[str] = set()
    origins = [str(origin) if origin else None]
    if fallback_origin is not None and fallback_origin != origin:
        origins.append(str(fallback_origin))
    for target in targets(text):
        found: FileLookup | None = None
        tried: set[str] = set()
        for start in origins:
            path = workspace_path(target, roots, start)
            if path is None or path in tried:
                continue
            tried.add(path)
            found = lookups.get(path)
            if found is None:
                try:
                    found = lookup_file(path, list(bases), db=db, strict=strict)
                except OSError:
                    if strict:
                        raise
                    # A path the server may not read (an unreadable folder on the way)
                    # is no card; it must not cost the other files the text names.
                    found = FileLookup(None, False, False, None)
                lookups[path] = found
            if found.is_file:
                break
        if found is None or not found.allowed or not found.is_file or found.path is None:
            continue
        canonical = str(found.path)
        artifact_id = str(found.artifact["id"]) if found.artifact else None
        if canonical in seen_paths or (artifact_id and artifact_id in seen_ids):
            continue
        if found.artifact:
            card = reference_card(db, found.artifact, user_id)
        else:
            # An identity without a live owner is not an unregistered file. In particular,
            # a retired file must not reappear as an openable file-only card.
            if found.has_identity:
                continue
            card = file_card(canonical, registry_service.classify(found.path))
        if card is not None:
            seen_paths.add(canonical)
            if artifact_id:
                seen_ids.add(artifact_id)
            if covered and artifact_id and covered.get(artifact_id):
                card["covered_by_ask"] = sorted(covered[artifact_id])
            cards.append(card)
    return cards
