"""A project- or workspace-wide lesson becomes one backlog issue for the conductor.

A worker cannot write another thread's plan (plans are actor-bound), and the
project's intake route for candidate work is a GitHub issue under the owning
lane's label (coordination model, Work intake). The issue carries the lesson
rewritten as an impersonal rule, never the entry text, the user's words or a
thread id, and a marker that makes creation idempotent across restarts.

The issue goes to the repository of the thread's own project, as its project
repository policy registers it; workspace-wide lessons too. Nothing is filed
anywhere else: with no registered GitHub repository the lesson stays unplaced.
Nothing leaves this computer from a Local only thread or project, or from a thread
that was once in such a project, and nothing is filed in a repository GitHub does
not report as private (#4444).
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

_LANE = re.compile(r"Backlog lane:\s*(lane:[a-z0-9-]+)")
_REMOTE = re.compile(r"github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?/?$")
_RUN_WORDS = 6

_CELLS = {
    ("project", "every_turn"): "project context/",
    ("project", "task_start"): "project skills/",
    ("project", "lookup"): "shared/<category>/",
    ("everywhere", "every_turn"): "workspace context/50-USER-PROFILE.md",
    ("everywhere", "task_start"): "workspace skills/",
    ("everywhere", "lookup"): "workspace USER.md",
}


@dataclass(frozen=True)
class ProposalResult:
    """``outcome`` is ``proposed``, ``deferred`` or ``stays``."""

    outcome: str
    reason: str
    url: str | None = None


def marker(thread_id: str, entry_id: int, revision: int) -> str:
    """The local commit trailer naming one placed entry revision; never sent anywhere.

    Issues filed before #4444 end with it, so ``_filed`` still recognizes it.
    """
    return f"Placement: {thread_id}/{entry_id}@{revision}"


def issue_marker(thread_id: str, entry_id: int, revision: int) -> str:
    """The same identity for a published issue, without the thread id in it."""
    digest = hashlib.sha256(marker(thread_id, entry_id, revision).encode()).hexdigest()
    return f"Placement: {digest[:32]}"


def is_local_only(db: sqlite3.Connection, thread_id: str) -> bool:
    """Whether the thread, or a project it is or was in, keeps its content on this computer.

    A thread that left a Local only project has a cut (``project_fence``), which
    is 0 when it left with no messages. The whole thread counts, lessons saved
    after the move too: an entry records no message number, and checkpoints carry
    earlier entries forward. A missing thread reads as Local only: nothing is
    published for an owner whose setting cannot be read.
    """
    from llm.locality import locality_cause, project_cloud_models_off

    row = db.execute(
        "SELECT local_only, project_id, local_only_cut_seq FROM threads WHERE id=?", (thread_id,)
    ).fetchone()
    if row is None or row["local_only_cut_seq"] is not None:
        return True
    return locality_cause(
        thread_local_only=bool(row["local_only"]),
        cloud_off=project_cloud_models_off(row["project_id"], db=db),
    ) is not None


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower())


def shares_run(candidate: str, source: str, run: int = _RUN_WORDS) -> bool:
    """Whether ``candidate`` repeats a source run, up to ``run`` words."""
    mine = _tokens(candidate)
    if not mine:
        return False
    run = min(run, len(mine))
    words = _tokens(source)
    seen = {tuple(words[i:i + run]) for i in range(len(words) - run + 1)}
    return any(tuple(mine[i:i + run]) in seen for i in range(len(mine) - run + 1))


def thread_user_names(db: sqlite3.Connection, thread_id: str) -> list[str]:
    """The names the screen keeps out of a publication: the thread's user.

    The one lookup staging and the worker share, so they cannot disagree on who
    is known. A thread with no user id (NULL or empty) names nobody: reading it
    as the text ``None`` would refuse any lesson that says "none".
    """
    row = db.execute("SELECT user_id FROM threads WHERE id=?", (thread_id,)).fetchone()
    return [str(row[0])] if row is not None and row[0] else []


def p3_violation(text: str, entry_text: str, user_names: list[str]) -> bool:
    """The widening rule: rephrased, and naming nobody."""
    return p3_problem(text, entry_text, user_names) is not None


def p3_problem(text: str, entry_text: str, user_names: list[str]) -> str | None:
    """Why ``text`` may not be published, said so its author can rephrase.

    The one name screen for everything placement publishes (#2668). A name
    matches in any form (``Alex's``, ``Alex,``): ``user_names`` in any case,
    and each word of a person the source names (see ``_named_people``) when
    the candidate capitalizes it too, so a surname or a third party is refused
    as well as the user.
    """
    if shares_run(text, entry_text):
        return f"it repeats {_RUN_WORDS} or more words of the lesson in a row"
    named = names_in(text, entry_text, user_names)
    if named:
        return f"it names {', '.join(sorted(named))}"
    return None


def unpublishable(
    db: sqlite3.Connection, thread_id: str, entry_text: str, *, text: str, rationale: str,
) -> str | None:
    """Why this proposal may not be published, said so its author can act on it.

    The worker runs the same checks before filing; said at the answer, the
    author rephrases or picks another home in the same call instead of the
    lesson silently going nowhere. Whether the repository is private needs
    GitHub, so only the worker checks that.
    """
    if is_local_only(db, thread_id):
        return (
            "this chat or its project is Local only, or the chat was once in a "
            "Local only project, and a project or everywhere lesson is proposed "
            "as a GitHub issue, so it can't be proposed from here. Answer q1 agent "
            "to write it to this thread's own file (a place call then takes verdict "
            "written), or leave the entry as it is"
        )
    names = thread_user_names(db, thread_id)
    for part, words in (("text", text), ("rationale", rationale)):
        problem = p3_problem(words, entry_text, names)
        if problem:
            return (
                f"a proposal is published, and its {part} may not name a person "
                f"or copy the lesson: {problem}. Rephrase it as an impersonal "
                "rule and call again"
            )
    return None


def names_in(text: str, entry_text: str, user_names: list[str]) -> set[str]:
    """The person-name words ``text`` carries, by the rule ``p3_problem`` applies."""
    words = {_bare(word) for word in _WORD.findall(text)}
    lowered = {word.lower() for word in words}
    return {
        part for name in user_names for part in _tokens(name)
        if len(part) >= 3 and part in lowered
    } | (_named_people(entry_text) & words)


_WORD = re.compile(r"[A-Za-z0-9]+(?:['’][A-Za-z]+)*")
_CAPITALIZED = re.compile(r"[A-Z][a-z]+(?:['’][A-Za-z]+)*")
_SENTENCES = re.compile(r"(?<=[.!?;:])\s+|\n+")
#: Closed-class words a sentence may open with; their capital is grammar.
_OPENERS = frozenset(
    "a an the this that these those it its our your their my his her we you they "
    "if when while after before once since until unless because though where why "
    "how what which who and but or so then also for in on at to from with by of "
    "as every each all any some no not only never always".split()
)


def _bare(word: str) -> str:
    """The word without a possessive or contraction tail."""
    return re.split(r"['’]", word, maxsplit=1)[0]


def _named_people(source: str) -> set[str]:
    """Each word, three letters or more, of a name-shaped run in ``source``.

    A run is two or more adjacent capitalized words within one sentence (the
    caller gives one field per line). Capitals that grammar or a heading
    forced name nobody: a sentence's first word is never a name, though it
    still joins a run (``Dana Whitfield approved`` names ``Whitfield``), a
    closed-class opener (``The``, ``When``) joins nothing, and a heading
    (title case, no closing punctuation) is skipped. A product name mid-
    sentence (``Claude Code``) reads as a person; staging refuses it with the
    words to drop, so the author rephrases instead of the lesson being lost.
    """
    names: set[str] = set()
    for sentence in _SENTENCES.split(source):
        words = [_bare(word) for word in _WORD.findall(sentence)]
        capital = [bool(_CAPITALIZED.fullmatch(word)) for word in words]
        if _heading(sentence, words, capital):
            continue
        if words and words[0].lower() in _OPENERS:
            capital[0] = False
        run: list[tuple[int, str]] = []
        for index, (word, up) in enumerate([*zip(words, capital), ("", False)]):
            if up:
                run.append((index, word))
                continue
            if len(run) >= 2:
                names.update(
                    part for at, part in run if at > 0 and len(part) >= 3
                )
            run = []
    return names


def _heading(sentence: str, words: list[str], capital: list[bool]) -> bool:
    """Title case with no closing punctuation, as a lesson title is written."""
    return (
        len(words) >= 3
        and not sentence.rstrip().endswith((".", "!", "?"))
        and all(up for word, up in zip(words, capital) if len(word) >= 4)
    )


def resolvable_ref(db: sqlite3.Connection, thread_id: str, refs: list[dict]) -> bool:
    """A wider audience needs a source a reviewer can open, not a description."""
    for ref in refs:
        kind, value = ref.get("kind"), str(ref.get("reference") or "").strip()
        if kind == "message" and db.execute(
            "SELECT 1 FROM messages WHERE thread_id=? AND id=?", (thread_id, value)
        ).fetchone():
            return True
        if kind == "turn" and db.execute(
            "SELECT 1 FROM active_turns WHERE thread_id=? AND id=?", (thread_id, value)
        ).fetchone():
            return True
        if kind == "file" and value and _workspace_path(value).is_file():
            return True
    return False


def _workspace_path(value: str) -> Path:
    path = Path(value).expanduser()
    if path.is_absolute():
        return path
    from infra.config import WORKSPACE

    return Path(WORKSPACE) / path


def backlog_target(
    db: sqlite3.Connection, project_id: str | None
) -> tuple[str | None, str | None]:
    """The conductor's lane label and the project's GitHub repository."""
    from infra.conductor import get_scope_coordinator

    conductor = get_scope_coordinator(project_id or "workspace", db=db)
    label = None
    repo_project = project_id
    if conductor:
        row = db.execute(
            "SELECT agent_notes, project_id FROM threads WHERE id=?", (conductor,)
        ).fetchone()
        if row is not None:
            match = _LANE.search(str(row["agent_notes"] or ""))
            label = match.group(1) if match else None
            repo_project = repo_project or row["project_id"]
    repo = None
    if repo_project:
        from infra.project_repo_policy import get_project_repo_policies

        for policy in get_project_repo_policies(repo_project, db=db).values():
            repo = _github_repo(Path(policy.path))
            if repo:
                break
    return label, repo


def _github_repo(path: Path) -> str | None:
    import subprocess

    from infra.backend_git import git_argv

    result = subprocess.run(
        git_argv("-C", str(path), "remote", "get-url", "origin"),
        capture_output=True, text=True, timeout=10, check=False,
    )
    match = _REMOTE.search(result.stdout.strip())
    return match.group(1) if match else None


def _filed(
    repo: str, thread_id: str, entry_id: int, revision: int,
) -> tuple[bool, str | None]:
    """Whether GitHub could be searched, and the address of this entry's issue if it has one.

    A filed lesson stays active and comes round for review again, so this is the
    normal second visit, not only a restart. An issue filed before #4444 ends
    with ``marker``, which holds the thread id: it is matched here and never sent.
    Those issues are found by words every proposal carries, oldest first, so the
    ones filed since can't push them past the limit.
    """
    from connections.github_run import run_gh

    current = issue_marker(thread_id, entry_id, revision)
    earlier = marker(thread_id, entry_id, revision)
    for search, limit, mark in (
        (f'"{current}" in:body', "5", current),
        ('"Proposed rule for" in:body sort:created-asc', "1000", earlier),
    ):
        found = run_gh([
            "issue", "list", "--repo", repo, "--state", "all", "--limit", limit,
            "--search", search, "--json", "url,body",
        ])
        if found.returncode != 0:
            return False, None
        for issue in json.loads(found.stdout or "[]"):
            if mark in map(str.strip, str(issue.get("body") or "").splitlines()):
                return True, issue["url"]
    return True, None


def file_issue(
    *,
    repo: str,
    label: str,
    thread_id: str,
    entry_id: int,
    revision: int,
    q1: str,
    q2: str,
    rule: str,
    rationale: str,
) -> ProposalResult:
    """File the rule once, only in a repository GitHub reports as private.

    The search comes first: an issue that already exists keeps its address even
    if the repository is no longer private. It sends no lesson text and writes
    nothing; the rule is sent only after the visibility read passes.
    """
    from connections.github_run import run_gh

    searched, existing = _filed(repo, thread_id, entry_id, revision)
    if not searched:
        return ProposalResult("deferred", "deferred-github-unavailable")
    if existing is not None:
        return ProposalResult("proposed", "proposed-existing", existing)
    seen = run_gh(["repo", "view", repo, "--json", "visibility", "--jq", ".visibility"])
    if seen.returncode != 0:
        return ProposalResult("deferred", "deferred-github-unavailable")
    if seen.stdout.strip() != "PRIVATE":
        return ProposalResult("stays", "repository-not-private")
    destination = _CELLS[(q1, q2)]
    prefix = "[workspace] " if q1 == "everywhere" else ""
    body = (
        f"Proposed rule for `{destination}`:\n\n> {rule}\n\n"
        f"Why this destination: {rationale}\n\n"
        "Source: a lesson saved on the CORSIA install that filed this issue. The "
        "chat it came from is left out on purpose, so judge the rule on its own "
        "before accepting it.\n\n"
        f"{issue_marker(thread_id, entry_id, revision)}\n"
    )
    created = run_gh(
        [
            "issue", "create", "--repo", repo, "--label", label,
            "--title", f"{prefix}Proposed rule for {destination}",
            "--body-file", "-",
        ],
        input_text=body,
    )
    if created.returncode != 0:
        return ProposalResult("deferred", "deferred-github-unavailable")
    url = created.stdout.strip().splitlines()[-1] if created.stdout.strip() else None
    return ProposalResult("proposed", "proposed", url)
