"""Deterministic tripwires for the staged outside-PR diff."""

from __future__ import annotations

import hashlib
import re
from pathlib import PurePosixPath

ENCODED_BOUND = 256
ENCODED = re.compile(r"[A-Za-z0-9+/=_-]+")
HIDDEN = re.compile(r"[\u00ad\u061c\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\U000e0000-\U000e007f]")
LOCKFILES = frozenset({"package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml",
                       "Cargo.lock", "Pipfile.lock", "poetry.lock", "uv.lock", "Gemfile.lock",
                       "composer.lock", "go.sum"})
BUILD_FILES = frozenset({"package.json", "setup.py", "setup.cfg", "pyproject.toml", "Makefile"})


def edited_item_version(item: dict, *, review: bool) -> str | None:
    """Version an edited GitHub item consistently at intake and staging."""
    item_id = item.get("id")
    if item_id is None:
        return None
    if review:
        body = item.get("body")
        suffix = hashlib.sha256(body.encode("utf-8", "surrogatepass")).hexdigest()[:12] if isinstance(body, str) else None
    else:
        suffix = item.get("updated_at")
    return f"{item_id}:{suffix}" if suffix else None


def _path_rules(path: str, ci_paths: set[str]) -> set[str]:
    parts = PurePosixPath(path).parts
    name = PurePosixPath(path).name
    hits = set()
    if parts and parts[0] == ".github":
        hits.add("floor.github_dir")
    if (path in ci_paths or name in LOCKFILES or name in BUILD_FILES
            or (name.startswith("requirements") and name.endswith(".txt"))):
        hits.add("floor.ci_file")
    if (name in {"SKILL.md", "AGENTS.md", "CLAUDE.md"}
            or "skills" in parts[:-1]
            or (name.endswith(".md") and "context" in parts[:-1])
            or path.startswith("backend/prompts/")):
        hits.add("floor.agent_instructions")
    return hits


def _encoded_hit(lines: list[str]) -> bool:
    run = 0
    in_file_header = False
    for line in lines:
        if line.startswith("diff --git "):
            in_file_header = True
        elif line.startswith("@@"):
            in_file_header = False
        if not line.startswith("+") or (in_file_header and line.startswith("+++ ")):
            run = 0
            continue
        text = line[1:].strip()
        matches = list(ENCODED.finditer(text))
        if matches and matches[0].span() == (0, len(text)):
            run += len(text)
        else:
            run = len(matches[-1].group()) if matches and matches[-1].end() == len(text) else 0
        if run >= ENCODED_BOUND or any(len(match.group()) >= ENCODED_BOUND for match in matches):
            return True
    return False


def _header_names(text: str) -> set[str]:
    """One path as git writes it in a header, where a tab may follow it.

    A name git quotes counts under both spellings, the escaped one the diff shows and the real one.
    """
    text = text.removesuffix("\t")
    if not text.startswith('"'):
        return {text}
    shown = text[1:-1]
    real = shown.encode().decode("unicode_escape", "replace").encode("latin-1", "replace").decode("utf-8", "replace")
    return {shown, real}


def diff_paths(diff: str) -> set[str]:
    """Extract old and new paths from diff headers, including renames.

    Names come from each file's own header lines; the "diff --git" line is read only when there are none.
    """
    paths: set[str] = set()
    for entry in re.split(r"^diff --git ", diff, flags=re.MULTILINE)[1:]:
        both, *header = entry.split("\n@@", 1)[0].split("\n")
        found = {name[2:] for line in header
                 if line.startswith(("--- ", "+++ ")) and line[4:] != "/dev/null" for name in _header_names(line[4:])}
        found |= {name for line in header if line.startswith(("rename from ", "rename to ", "copy from ", "copy to "))
                  for name in _header_names(line.split(" ", 2)[2])}
        # A mode-only, binary or empty-file change has only this line, which then names one path twice.
        paths |= found or {name[2:] for name in _header_names(both[:len(both) // 2])}
    return paths


def workflow_paths(diff: str, workflows: list[str]) -> set[str]:
    """Changed paths appearing as literal tokens anywhere in workflow text.

    This static tripwire cannot discover indirect or variable-selected execution.
    """
    found = set()
    for path in diff_paths(diff):
        token = re.compile(r"(?:^|[\s\"'])(?:\./)?" + re.escape(path) + r"(?=$|[\s\"'])")
        if any(token.search(text) for text in workflows):
            found.add(path)
    return found


def floor_hits(diff: str, *, ci_paths: set[str] | None = None) -> set[str]:
    """Return matched rule IDs; ci_paths are literal tokens in workflow text."""
    hits: set[str] = set()
    ci = ci_paths or set()
    for path in diff_paths(diff):
        hits.update(_path_rules(path, ci))
    lines = diff.splitlines()
    for line in lines:
        if line.startswith(("Binary files ", "GIT binary patch")):
            hits.add("floor.binary")
        elif (line.startswith(("new file mode 120000", "old mode 120000", "new mode 120000", "deleted file mode 120000"))
              or (line.startswith("index ") and line.endswith(" 120000"))):
            hits.add("floor.symlink")
        if HIDDEN.search(line):
            hits.add("floor.hidden_chars")
    if _encoded_hit(lines):
        hits.add("floor.encoded_blob")
    return hits
