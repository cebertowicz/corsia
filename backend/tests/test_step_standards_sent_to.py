"""What a reader of a workflow step is told of standards files that were sent to someone else.

A bakery's order rules say "Minimum order: 12.", and change to 24 while the work is under way. Each read
is the plan tool's own operation, and each expected reply is written out whole.
"""

from __future__ import annotations

import json

import pytest
from loguru import logger

from core import step_standards as ss
from core.step_standards_reply import NAMED_NOTE, NOTICE_FIRST, NOTICE_LATER
from plans import service
from tests.asked_helpers import PUBLIC, STEPS, attach, piece, run
from tests.child_parent_notice_helpers import db
from tests.plan_writer_authorizer import raw_plan_seed
from tests.review_settle_helpers import AUTHOR, thread
from tests.test_asked_status import start
from tools import plans as plan_tools

__all__ = ["db"]

TWELVE, TWENTY_FOUR, THIRTY = "Minimum order: 12.\n", "Minimum order: 24.\n", "Minimum order: 30.\n"
OWNER = f"Bakery orders (thread {AUTHOR})"
NOTICE = (
    "A file marked `sent_to` was not sent to you. Read it before you work on or judge this step, and say in "
    "your result which revision of it you read."
)
NO_ONE = "no one on record for this step"
THREE_STEPS = [
    {"id": "count", "title": "Count", "check": "Counted", "difficulty": "routine"},
    *STEPS,
]
NESTED = [
    {"id": "part", "title": "Part", "workflow": "general-work", "version": "v1", "difficulty": "routine",
     "steps": [{"id": "inner", "title": "Inner", "check": "Done", "difficulty": "routine"}]},
    *STEPS,
]


class _Open:
    """The test's one connection, which the tool may not close."""

    def __init__(self, connection) -> None:
        self._connection = connection

    def __getattr__(self, name):
        return getattr(self._connection, name)

    def close(self) -> None:
        pass


class Rules:
    """The workflow's standards files, one for each scope, each owned by the workflow's owner."""

    def __init__(self, root) -> None:
        self.roots = {scope: root / scope for scope in ("workspace", "project")}
        for folder in self.roots.values():
            (folder / "shared" / "standards").mkdir(parents=True)

    def path(self, scope: str = "workspace"):
        return (self.roots[scope] / "shared" / "standards" / "general-work.md").resolve()

    def say(self, text: str, scope: str = "workspace") -> str:
        """Write the file; the revision a reader is shown for it."""
        import hashlib

        self.path(scope).write_text(text)
        return hashlib.sha256(text.encode()).hexdigest()[:8]

    def entry(self, scope: str = "workspace", **more: str) -> dict:
        return {"scope": scope, "path": str(self.path(scope)), **more}


@pytest.fixture
def rules(tmp_path, monkeypatch, db):
    found = Rules(tmp_path)
    monkeypatch.setattr(
        ss, "_scope_roots", lambda _db, _owner: [(scope, scope, root) for scope, root in found.roots.items()])
    monkeypatch.setattr("registry.instruction_owners.recorded_owner", lambda path, db: "lead")
    monkeypatch.setattr("registry.instruction_owners.workflow_owner", lambda file, db, workflows=None: None)
    monkeypatch.setattr("registry.instruction_owners.get_scope_coordinator", lambda *_a, **_k: "lead")
    monkeypatch.setattr(plan_tools, "get_db", lambda: _Open(db))
    db.execute("UPDATE threads SET title='Bakery orders' WHERE id=?", (AUTHOR,))
    db.commit()
    return found


def reply(db, reader: str, node_id: str, *, owner: str = AUTHOR) -> dict:
    from infra.thread_confinement import Reader

    row = db.execute("SELECT user_id, project_id FROM threads WHERE id=?", (reader,)).fetchone()
    read = {"thread_id": None if reader == owner else owner, "node_id": node_id}
    return json.loads(json.dumps(
        plan_tools._current_operation(reader, row, False, read, Reader.from_tool({})), sort_keys=True))


def standards(db, reader: str, node_id: str, *, owner: str = AUTHOR) -> dict | None:
    return reply(db, reader, node_id, owner=owner).get("standards")


def receipts(db) -> list[tuple]:
    return [tuple(row) for row in db.execute(
        "SELECT node_id, thread_id, kind FROM step_standards_receipts ORDER BY created_at, id")]


def sent_to(db, rules, text: str = TWELVE, *, steps=STEPS):
    """The author starts the estimate and is sent the rules; the run's steps by title."""
    rules.say(text)
    _phase, found = run(db, parent=piece(db), steps=steps)
    start(db, found["Estimate"])
    assert "text" in json.dumps(standards(db, AUTHOR, found["Estimate"]))
    return found


def changed(now: str, sent: str, name: str = "Bakery orders") -> str:
    return (
        f"current revision {now}. {name} was sent {sent}, so work on this step may follow {sent}, not the current "
        f"text. Only the fingerprint of {sent} was recorded, not its text."
    )


def earlier(sent: str, step: str = "Estimate", who: str = OWNER) -> str:
    return (
        f'On step "{step}" of this run, {who} was sent revision {sent} of this file. It has changed since, so that '
        f"step's work may follow {sent}, not the current text. Only the fingerprint of {sent} was recorded, not its "
        "text. Say in your result which revision you used."
    )


# --- nothing new: the reply as it was ---


def test_the_doers_reads_are_as_they_were(db, rules):
    first = rules.say(TWELVE)
    _phase, steps = run(db, parent=piece(db))
    assert standards(db, AUTHOR, steps["Estimate"]) == {"files": [rules.entry()]}  # not started: no receipt yet
    start(db, steps["Estimate"])

    assert standards(db, AUTHOR, steps["Estimate"]) == {
        "files": [rules.entry(revision=first, text=TWELVE)], "notice": NOTICE_FIRST}
    assert standards(db, AUTHOR, steps["Estimate"]) == {
        "files": [rules.entry(revision_sent=first)], "notice": NOTICE_LATER}
    now = rules.say(TWENTY_FOUR)
    assert standards(db, AUTHOR, steps["Estimate"]) == {
        "files": [rules.entry(
            revision_sent=first, changed_since=f"current revision {now}; read the file for the current text.")],
        "notice": NOTICE_LATER,
    }


def test_a_helpers_own_later_read_is_as_it_was(db, rules):
    first = rules.say(TWELVE)
    _phase, steps = run(db, parent=piece(db))
    attach(db, steps["Estimate"], "helper")
    assert standards(db, "helper", steps["Estimate"]) == {
        "files": [rules.entry(revision=first, text=TWELVE)], "notice": NOTICE_FIRST}
    assert standards(db, "helper", steps["Estimate"]) == {
        "files": [rules.entry(revision_sent=first)], "notice": NOTICE_LATER}


def test_a_public_reviewers_reads_are_as_they_were(db, rules):
    """Its findings are posted in public, so these replies name no agent or thread."""
    first = rules.say(TWELVE)
    steps = sent_to(db, rules, steps=PUBLIC)
    now = rules.say(TWENTY_FOUR)
    attach(db, steps["Review"], "reviewer")

    assert standards(db, "reviewer", steps["Review"]) == {
        "files": [rules.entry(revision=now, text=TWENTY_FOUR)], "notice": NOTICE_FIRST}
    assert standards(db, "reviewer", steps["Review"]) == {
        "files": [rules.entry(revision_sent=now)], "notice": NOTICE_LATER}
    assert standards(db, "reviewer", steps["Estimate"]) == {
        "files": [rules.entry(
            revision_sent=first, changed_since=f"current revision {now}; read the file for the current text.")],
        "notice": NOTICE_LATER,
    }


def test_a_public_reviewer_is_not_told_of_a_file_with_no_receipt(db, rules):
    rules.say(TWELVE)
    _phase, steps = run(db, parent=piece(db), steps=PUBLIC)
    attach(db, steps["Review"], "reviewer")
    assert standards(db, "reviewer", steps["Estimate"]) == {"files": [rules.entry()]}


@pytest.mark.parametrize("title", ["Estimate run", "Part"])
def test_a_read_of_a_run_is_as_it_was(db, rules, title):
    """No text is ever sent on a run, nested or not: only its steps can say who was sent what."""
    rules.say(TWELVE)
    phase, steps = run(db, parent=piece(db), steps=NESTED)
    thread(db, "helper")
    assert standards(db, "helper", {**steps, "Estimate run": phase.id}[title]) == {"files": [rules.entry()]}


# --- each row ---


def test_a_file_sent_to_another_agent(db, rules):
    first = rules.say(TWELVE)
    steps = sent_to(db, rules)
    thread(db, "helper")
    assert standards(db, "helper", steps["Estimate"]) == {
        "files": [rules.entry(revision_sent=first, sent_to=f"{OWNER}, not you")], "notice": NOTICE}


def test_a_file_sent_to_another_agent_and_changed_since(db, rules):
    first = rules.say(TWELVE)
    steps = sent_to(db, rules)
    now = rules.say(TWENTY_FOUR)
    attach(db, steps["Estimate"], "helper")
    before = receipts(db)
    assert standards(db, "helper", steps["Estimate"]) == {
        "files": [rules.entry(
            revision_sent=first, sent_to=f"{OWNER}, not you", changed_since=changed(now, first))],
        "notice": NOTICE,
    }
    assert receipts(db) == before


def test_a_file_with_no_receipt_on_another_agents_plan(db, rules):
    first = rules.say(TWELVE)
    _phase, steps = run(db, parent=piece(db))
    thread(db, "helper")
    assert standards(db, "helper", steps["Estimate"]) == {
        "files": [rules.entry(revision=first, sent_to=NO_ONE)], "notice": NOTICE}
    assert receipts(db) == []


def test_a_reviewers_first_read_names_the_revision_the_work_was_sent(db, rules):
    first = rules.say(TWELVE)
    steps = sent_to(db, rules)
    now = rules.say(TWENTY_FOUR)
    attach(db, steps["Review"], "reviewer")

    assert standards(db, "reviewer", steps["Review"]) == {
        "files": [rules.entry(revision=now, text=TWENTY_FOUR, sent_earlier=earlier(first))], "notice": NOTICE_FIRST}
    assert receipts(db)[-1] == (steps["Review"], "reviewer", "delivered")
    assert standards(db, "reviewer", steps["Review"]) == {
        "files": [rules.entry(revision_sent=now)], "notice": NOTICE_LATER}  # sent to it now: said once


# --- who and what counts ---


def test_a_file_only_named_to_another_agent_counts_as_not_sent(db, rules):
    long = "Minimum order: 12. " * 3000
    first = rules.say(long)
    _phase, steps = run(db, parent=piece(db))
    start(db, steps["Estimate"])
    assert standards(db, AUTHOR, steps["Estimate"]) == {
        "named": [rules.entry(revision=first, note=NAMED_NOTE)]}
    assert standards(db, AUTHOR, steps["Estimate"]) == {"files": [rules.entry()]}
    thread(db, "helper")
    assert standards(db, "helper", steps["Estimate"]) == {
        "files": [rules.entry(revision=first, sent_to=NO_ONE)], "notice": NOTICE}


def test_an_owner_is_told_its_helper_was_sent_the_text(db, rules):
    first = rules.say(TWELVE)
    _phase, steps = run(db, parent=piece(db))
    attach(db, steps["Estimate"], "helper")
    db.execute("UPDATE threads SET title='Counter' WHERE id='helper'")
    db.commit()
    standards(db, "helper", steps["Estimate"])
    now = rules.say(TWENTY_FOUR)
    assert standards(db, AUTHOR, steps["Estimate"]) == {
        "files": [rules.entry(
            revision_sent=first, sent_to="Counter (thread helper), not you",
            changed_since=changed(now, first, "Counter"))],
        "notice": NOTICE,
    }


def test_the_step_a_plan_call_names_next_says_so_too(db, rules):
    from core.plan_result_delivery import attach_plan_result

    first = rules.say(TWELVE)
    _phase, steps = run(db, parent=piece(db))
    result = {"next": {"selected": {"id": steps["Estimate"], "how": "already_active"}}}
    attach_plan_result(db, result, AUTHOR, False)
    assert result["next"]["selected"].pop("standards") == {"files": [rules.entry()]}  # as it was

    attach(db, steps["Estimate"], "helper")
    standards(db, "helper", steps["Estimate"])
    attach_plan_result(db, result, AUTHOR, False)
    assert result["next"]["selected"]["standards"] == {
        "files": [rules.entry(revision_sent=first, sent_to="New Chat (thread helper), not you")], "notice": NOTICE}


def test_only_the_latest_earlier_revision_that_differs_is_named(db, rules):
    rules.say(TWELVE)
    _phase, steps = run(db, parent=piece(db), steps=THREE_STEPS)
    attach(db, steps["Count"], "counter")
    standards(db, "counter", steps["Count"])
    second = rules.say(TWENTY_FOUR)
    attach(db, steps["Estimate"], "helper")
    standards(db, "helper", steps["Estimate"])
    now = rules.say(THIRTY)
    attach(db, steps["Review"], "reviewer")

    [entry] = standards(db, "reviewer", steps["Review"])["files"]
    assert entry == rules.entry(
        revision=now, text=THIRTY, sent_earlier=earlier(second, who="New Chat (thread helper)"))


def test_an_earlier_revision_that_is_current_is_not_named(db, rules):
    first = rules.say(TWELVE)
    steps = sent_to(db, rules)
    attach(db, steps["Review"], "reviewer")
    assert standards(db, "reviewer", steps["Review"]) == {
        "files": [rules.entry(revision=first, text=TWELVE)], "notice": NOTICE_FIRST}


def test_an_agent_that_was_sent_the_earlier_revision_itself_is_not_told(db, rules):
    rules.say(TWELVE)
    _phase, steps = run(db, parent=piece(db))
    attach(db, steps["Estimate"], "helper")
    standards(db, "helper", steps["Estimate"])
    with raw_plan_seed(db):
        db.execute("UPDATE plan_nodes SET state='accepted' WHERE id=?", (steps["Estimate"],))
    db.commit()
    now = rules.say(TWENTY_FOUR)
    attach(db, steps["Review"], "helper")
    assert standards(db, "helper", steps["Review"]) == {
        "files": [rules.entry(revision=now, text=TWENTY_FOUR)], "notice": NOTICE_FIRST}


def test_an_agent_with_no_title_is_named_by_its_thread(db, rules):
    steps = sent_to(db, rules)
    db.execute("UPDATE threads SET title=NULL WHERE id=?", (AUTHOR,))
    db.commit()
    thread(db, "helper")
    [entry] = standards(db, "helper", steps["Estimate"])["files"]
    assert entry["sent_to"] == f"{AUTHOR} (thread {AUTHOR}), not you"


def test_a_public_review_in_the_readers_own_plan_does_not_count(db, rules):
    first = rules.say(TWELVE)
    steps = sent_to(db, rules, steps=PUBLIC)
    now = rules.say(TWENTY_FOUR)
    attach(db, steps["Review"], "reviewer")
    standards(db, "reviewer", steps["Review"])
    assert standards(db, AUTHOR, steps["Review"]) == {
        "files": [rules.entry(revision_sent=now, sent_to="New Chat (thread reviewer), not you")], "notice": NOTICE}
    assert first != now


# --- a whole text and a file sent to another agent, in one reply ---


def test_the_new_sentence_follows_the_first_time_notice(db, rules):
    first = rules.say(TWELVE)
    steps = sent_to(db, rules)
    own = rules.say("Round up.\n", "project")
    attach(db, steps["Estimate"], "helper")
    assert standards(db, "helper", steps["Estimate"]) == {
        "files": [
            rules.entry("project", revision=own, text="Round up.\n"),
            rules.entry(revision_sent=first, sent_to=f"{OWNER}, not you"),
        ],
        "notice": f"{NOTICE_FIRST} {NOTICE}",
    }


def test_a_reply_with_the_new_fields_keeps_within_its_budget(db, rules, monkeypatch):
    """A whole text that fits only without them is named instead, as one that never fitted is."""
    from core import step_standards_reply as wording

    rules.say(TWELVE)
    steps = sent_to(db, rules)
    rules.say(TWENTY_FOUR)
    attach(db, steps["Review"], "reviewer")
    sizes: list[int] = []
    real = wording._estimate_tokens
    monkeypatch.setattr(wording, "_estimate_tokens", lambda text: sizes.append(real(text)) or sizes[-1])

    def first_read() -> dict:
        db.execute("DELETE FROM step_standards_receipts WHERE thread_id='reviewer'")
        db.commit()
        found = standards(db, "reviewer", steps["Review"])
        assert found is not None
        return found

    assert "sent_earlier" in first_read()["files"][0]
    monkeypatch.setattr(wording, "HARNESS_TOOL_RESULT_BUDGET_TOKENS", sizes[-1] - 1)
    with monkeypatch.context() as untold:
        untold.setattr("plans.public.may_tell_about_step", lambda *_a, **_k: False)
        assert first_read()["files"][0]["text"] == TWENTY_FOUR  # without them it fits
    db.execute("DELETE FROM step_standards_receipts WHERE thread_id='reviewer'")
    db.commit()
    [named] = standards(db, "reviewer", steps["Review"])["named"]
    assert named["note"] == NAMED_NOTE and "sent_earlier" in named and "text" not in named
    assert receipts(db)[-1] == (steps["Review"], "reviewer", "named")


# --- the other steps of the run ---


def test_a_nested_runs_steps_and_an_archived_step_are_left_out(db, rules):
    rules.say(TWELVE)
    _phase, steps = run(db, parent=piece(db), steps=NESTED)
    for title, worker in (("Inner", "inner"), ("Estimate", "helper")):
        attach(db, steps[title], worker)
        assert "text" in json.dumps(standards(db, worker, steps[title]))
    rules.say(TWENTY_FOUR)
    thread(db, "reader")
    [entry] = standards(db, "reader", steps["Review"])["files"]
    assert 'On step "Estimate" of this run' in entry["sent_earlier"]
    with raw_plan_seed(db):
        db.execute("UPDATE plan_nodes SET archived_at='2026-01-01' WHERE id=?", (steps["Estimate"],))
    db.commit()
    [entry] = standards(db, "reader", steps["Review"])["files"]
    assert entry["sent_to"] == NO_ONE and "sent_earlier" not in entry


def test_the_lookup_scans_no_plan_and_no_receipts(db, rules):
    from core.step_standards_told import _EARLIER_SQL
    from plans.run_steps import OTHER_STEPS_SQL

    for sql, values in ((OTHER_STEPS_SQL, ("n1",)), (_EARLIER_SQL, ('["n1"]', "reader"))):
        plan = [row["detail"] for row in db.execute(f"EXPLAIN QUERY PLAN {sql}", values)]
        assert not [line for line in plan if line.startswith("SCAN") and "json_each" not in line], plan


# --- the project fence ---


def _fence(db, reader: str) -> None:
    """``other`` is a project whose text stays on this machine; ``reader`` runs outside it."""
    db.execute("INSERT INTO projects (id,name,created_at,updated_at) VALUES ('other','Other','t','t')")
    db.execute("INSERT INTO project_inference_policies(project_id,cloud_models_off) VALUES ('other',1)")
    db.execute(
        "INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES ('corsia_agent_thread_id',?,'t')",
        (json.dumps({"thread_id": reader}),))
    db.commit()


def test_a_reader_across_the_fence_gets_no_name_and_no_path(db, rules):
    steps = sent_to(db, rules)
    thread(db, "outside")
    _fence(db, "outside")
    db.execute("UPDATE threads SET project_id='other' WHERE id=?", (AUTHOR,))
    db.commit()
    said = json.dumps(reply(db, "outside", steps["Estimate"])["standards"])
    assert "Bakery orders" not in said and "general-work.md" not in said


def test_an_owner_is_not_given_the_name_of_a_helper_across_the_fence(db, rules):
    rules.say(TWELVE)
    _phase, steps = run(db, parent=piece(db))
    attach(db, steps["Estimate"], "helper")
    standards(db, "helper", steps["Estimate"])
    db.execute("UPDATE threads SET title='Counter' WHERE id='helper'")
    _fence(db, AUTHOR)
    db.execute("UPDATE threads SET project_id='other' WHERE id='helper'")
    db.commit()
    [entry] = standards(db, AUTHOR, steps["Estimate"])["files"]
    assert entry["sent_to"].endswith("(thread helper), not you") and "Counter" not in json.dumps(entry)


# --- a lookup that fails ---


@pytest.mark.parametrize("lookup", [
    "plans.public.other_run_steps", "plans.public.may_tell_about_step", "doceditor.agent_name.agent_display_name",
])
def test_a_failed_lookup_costs_only_the_new_fields(db, rules, monkeypatch, lookup):
    first = rules.say(TWELVE)
    steps = sent_to(db, rules)
    now = rules.say(TWENTY_FOUR)
    attach(db, steps["Review"], "reviewer")

    def boom(*_a, **_k):
        raise RuntimeError("lookup failed")

    monkeypatch.setattr(lookup, boom)
    lines: list[str] = []
    sink = logger.add(lines.append, level="ERROR", format="{message}")
    try:
        found = standards(db, "reviewer", steps["Review"])
        assert len(lines) == 1 and "who else was sent the standards" in lines[0]
        assert found == {"files": [rules.entry(revision=now, text=TWENTY_FOUR)], "notice": NOTICE_FIRST}
        assert receipts(db)[-1] == (steps["Review"], "reviewer", "delivered")
        assert standards(db, "reviewer", steps["Estimate"]) == {
            "files": [rules.entry(
                revision_sent=first, changed_since=f"current revision {now}; read the file for the current text.")],
            "notice": NOTICE_LATER,
        }
        assert len(lines) == 2
    finally:
        logger.remove(sink)
    assert service.get_node(steps["Review"], db=db).spawned_thread_id == "reviewer"
