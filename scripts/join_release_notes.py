"""Join the release notes in changelog.d/ into CHANGELOG.md's Unreleased section.

usage: python3 scripts/join_release_notes.py

Each pull request that changes what a person sees or does adds its note as its
own file in changelog.d/, so two pull requests never edit the same lines. Run
this when a release is cut, before the list is grouped into the release's
section: every note goes under ``## Unreleased``, the whole list is put in
alphabetical order, and the joined files are deleted. Nothing is written if a
file can't be joined.
The path of each joined file goes to standard output, one a line, so the same
files can be deleted on another branch.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
UNRELEASED = "## Unreleased"


def note_bullets(text: str) -> list[str]:
    """Return a note file's bullets, one line each; text with no bullet is one."""
    bullets: list[list[str]] = []
    for line in text.splitlines():
        if line.startswith("- "):
            bullets.append([line[2:]])
        elif line.strip():
            if not bullets:
                bullets.append([])
            bullets[-1].append(line)
    joined = (" ".join(" ".join(parts).split()) for parts in bullets)
    return [f"- {bullet}" for bullet in joined if bullet]


def join(changelog: str, notes: list[str]) -> str:
    """Return the changelog with the notes added and Unreleased in alphabetical order."""
    lines = changelog.split("\n")
    if UNRELEASED not in lines:
        raise ValueError(f"CHANGELOG.md has no '{UNRELEASED}' heading")
    start = lines.index(UNRELEASED) + 1
    end = next((i for i in range(start, len(lines)) if lines[i].startswith("## ")), len(lines))
    first = next((i for i in range(start, end) if lines[i].startswith("- ")), end)
    intro = "\n".join(lines[:first]).rstrip("\n")
    bullets = [[note] for note in notes]
    for line in lines[first:end]:
        if line.startswith("- "):
            bullets.append([line])
        elif line.strip():
            bullets[-1].append(line)
    bullets.sort(key=lambda bullet: bullet[0].casefold())
    unreleased = "\n".join(line for bullet in bullets for line in bullet)
    return "\n".join([intro, "", unreleased, "", *lines[end:]]).rstrip("\n") + "\n"


def main(root: Path = REPO_ROOT) -> int:
    folder = root / "changelog.d"
    files = sorted(p for p in folder.glob("*") if not p.name.startswith("."))
    if not files:
        print("No release notes to join: changelog.d/ has no files.", file=sys.stderr)
        return 0
    notes: list[str] = []
    for path in files:
        bullets = note_bullets(path.read_text(encoding="utf-8")) if path.suffix == ".md" else []
        if not bullets:
            print(f"error: changelog.d/{path.name} is not a .md file with a note in it", file=sys.stderr)
            return 1
        notes.extend(bullets)
    changelog = root / "CHANGELOG.md"
    try:
        joined = join(changelog.read_text(encoding="utf-8"), notes)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    changelog.write_text(joined, encoding="utf-8")
    for path in files:
        path.unlink()
        print(f"changelog.d/{path.name}")
    print(f"Joined {len(notes)} release notes from {len(files)} files into CHANGELOG.md.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
