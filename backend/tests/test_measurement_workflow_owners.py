"""Who the Workflows section names as a workflow's owner when the workflow declares no measures.

Real skill files in a fresh workspace, the real skill resolver and the real registry: only the measured
workflow's owner is stubbed, as ``tests.test_measurement_workflows`` stubs it.
"""
from __future__ import annotations

import pytest

from api.measurement_workflow_threads import agents
from core.skill_resolution import resolve_effective_skills
from core.skill_scanning import WantedSkills, plain_name
from core.skill_validation import validate_skill_file
from infra.conductor import set_scope_coordinator
from infra.database import get_db
from registry import service as registry_service
from tests.project_ref_helpers import project_ref, write_project_context
from tests.skill_sidecar_helpers import workflow_skill
from tests.test_instruction_owners import workspace  # noqa: F401  (fixture)
from tests.test_measurement_workflows import (  # noqa: F401  (fixtures)
    CLOSE, INVOICE, NOW, V3, db, end_run, measured_owners, phase, plan, seed, step, table, thread,
)


@pytest.fixture
def alpha(workspace, db):  # noqa: F811
    """Project alpha's folder, with the seeded runs: ``billing`` ran INVOICE, ``root`` ran and measures CLOSE."""
    db.execute("UPDATE projects SET path=? WHERE id='alpha'", (project_ref("alpha"),))
    thread(db, "lead", title="Office lead")
    db.commit()
    write_project_context(workspace, "alpha")
    seed()
    return workspace / "projects" / "alpha"


def record_owner(path, owner: str) -> None:
    connection = get_db()
    try:
        registry_service.register_write_strict(owner, str(path), db=connection)
        connection.commit()
    finally:
        connection.close()


def shown(ref: str):
    """The owner the table names, checked against the one the opened workflow names."""
    row = next(row for row in table()["workflows"] if row["ref"] == ref)
    entry = table(workflow=ref)["workflows"][0]
    assert row["owner"] == entry["owner"]
    return row["owner"]


def test_a_workflow_with_no_measures_names_its_files_recorded_owner_and_not_its_runner(alpha) -> None:
    record_owner(workflow_skill(alpha, INVOICE) / "SKILL.md", "lead")

    assert shown(INVOICE) == {"id": "lead", "label": "Office lead"}


def test_a_measured_workflow_keeps_the_owner_it_had_whoever_owns_its_file(alpha) -> None:
    before = shown(CLOSE)
    record_owner(workflow_skill(alpha, CLOSE) / "SKILL.md", "lead")

    assert shown(CLOSE) == before == {"id": "root", "label": "Books agent"}


def test_a_workflow_in_an_agents_own_folder_is_that_agents(alpha) -> None:
    workflow_skill(alpha / ".threads" / "billing", INVOICE)

    assert shown(INVOICE) == {"id": "billing", "label": "Billing agent"}


def test_the_owner_a_shared_workflow_names_comes_before_its_files(alpha) -> None:
    """The rule a measured workflow's owner follows, so declaring measures later doesn't change the name shown."""
    record_owner(workflow_skill(alpha, INVOICE, owner="root") / "SKILL.md", "lead")

    assert shown(INVOICE) == {"id": "root", "label": "Books agent"}


def test_a_file_the_person_owns_reads_you_and_one_its_project_holds_reads_the_conductor(alpha, db) -> None:  # noqa: F811
    path = workflow_skill(alpha, INVOICE) / "SKILL.md"
    record_owner(path, "ui")
    assert shown(INVOICE) == {"id": "ui", "label": "the user", "viewer": True}

    db.execute("UPDATE artifact_registrations SET parent_thread_id='project:alpha' WHERE parent_thread_id='ui'")
    db.commit()
    assert shown(INVOICE) is None, "a project with no conductor has no one to name"
    assert set_scope_coordinator("alpha", "lead", db=db)
    db.commit()
    assert shown(INVOICE) == {"id": "lead", "label": "Office lead"}


@pytest.mark.parametrize("account, owner", [
    ("steve", {"id": "ui", "label": "the user", "viewer": True}),
    ("sam", {"id": "ui", "label": "sam", "viewer": False}),
])
def test_a_file_one_person_owns_is_not_shown_to_another_as_theirs(alpha, db, account, owner) -> None:  # noqa: F811
    record_owner(workflow_skill(alpha, INVOICE) / "SKILL.md", "ui")
    db.execute("UPDATE artifact_identities SET metadata=json_set(COALESCE(NULLIF(metadata,''),'{}'),'$.owner_user_id',?)"
               " WHERE type='skill'", (account,))
    db.commit()

    assert shown(INVOICE) == owner


def test_an_owner_with_no_agent_behind_it_is_not_shown_as_no_owner(alpha) -> None:
    workflow_skill(alpha, INVOICE, owner="nobody-here")

    assert shown(INVOICE) == {"id": "nobody-here", "label": "nobody-here"}


def test_a_file_with_no_recorded_owner_names_no_one(alpha) -> None:
    workflow_skill(alpha, INVOICE)

    assert shown(INVOICE) is None


def test_a_name_two_projects_use_shows_the_owner_of_the_one_last_run(alpha, workspace, db) -> None:  # noqa: F811
    record_owner(workflow_skill(alpha, INVOICE) / "SKILL.md", "lead")
    db.execute("INSERT INTO projects (id,name,path,created_at,updated_at) VALUES ('beta','Beta',?,'t','t')",
               (project_ref("beta"),))
    write_project_context(workspace, "beta")
    for name in ("beta-runner", "beta-lead"):
        thread(db, name, title=name)
    db.execute("UPDATE threads SET project_id='beta' WHERE id IN ('beta-runner','beta-lead')")
    plan(db, "plan-beta", "beta-runner")
    phase(db, "invoice-beta", "plan-beta", workflow=INVOICE, version=V3, created="2026-10-13T09:00:00Z")
    step(db, "beta-send", "plan-beta", "invoice-beta", "send", title="Send it", workflow=INVOICE,
         created="2026-10-13T09:10:00Z", ended="2026-10-13T09:20:00Z")
    end_run(db, "beta-send", "accepted")
    db.commit()
    record_owner(workflow_skill(workspace / "projects" / "beta", INVOICE) / "SKILL.md", "beta-lead")

    assert shown(INVOICE) == {"id": "beta-lead", "label": "beta-lead"}


def test_an_owner_known_from_the_file_is_not_woken_and_is_not_said_to_be_told(alpha, db, monkeypatch) -> None:  # noqa: F811
    """The history's owner is who a reached verdict wakes, so the file's owner is shown and never put there."""
    from api import measurement_workflows
    from core.workflow_verdict_read import read_snapshot

    collecting = {"word": "collecting", "reason": None, "inputs": {"minimum": 20, "n": 7}}
    monkeypatch.setattr(measurement_workflows, "_verdicts", lambda _db, _full: ({CLOSE: collecting}, {}))
    told = "CORSIA will try to tell the workflow owner when a result is reached."
    assert told in table(workflow=CLOSE)["workflows"][0]["summary"], "the measured workflow's owner is told"

    db.execute("DELETE FROM measure_definitions")
    db.commit()
    record_owner(workflow_skill(alpha, CLOSE) / "SKILL.md", "lead")

    entry = table(workflow=CLOSE)["workflows"][0]
    assert entry["owner"] == {"id": "lead", "label": "Office lead"}
    assert "Too early to decide." in entry["summary"] and told not in entry["summary"]
    assert {history.ref: history.owner for history in read_snapshot(db, now=NOW).workflows}[CLOSE] is None


def rename(folder, name: str) -> None:
    """Give the skill in ``folder`` another declared name, which validation accepts."""
    path = folder / "SKILL.md"
    path.write_text(path.read_text().replace(f"name: {folder.name}\n", f"name: {name}\n"))


def test_a_skill_is_found_by_its_declared_name_and_not_by_its_folders(alpha, workspace) -> None:  # noqa: F811
    """The runner uses the project's skill, so a workspace skill whose folder has the workflow's name isn't the one shown."""
    folder = workflow_skill(alpha, "invoices")
    rename(folder, INVOICE)
    record_owner(folder / "SKILL.md", "lead")
    record_owner(workflow_skill(workspace, INVOICE) / "SKILL.md", "root")

    assert shown(INVOICE) == {"id": "lead", "label": "Office lead"}


def test_a_folder_holding_another_workflows_skill_names_no_owner_for_its_own_name(alpha) -> None:
    before = shown(CLOSE)
    folder = workflow_skill(alpha, INVOICE)
    rename(folder, CLOSE)
    record_owner(folder / "SKILL.md", "lead")

    assert shown(CLOSE) == before == {"id": "root", "label": "Books agent"} and shown(INVOICE) is None


def test_the_latest_runs_agents_are_found_from_the_runs_and_not_from_every_plan(alpha, db) -> None:  # noqa: F811
    statements: list[str] = []
    db.set_trace_callback(statements.append)
    found = agents(db, ["run-1"])
    db.set_trace_callback(None)

    plans = [" / ".join(row[3] for row in db.execute(f"EXPLAIN QUERY PLAN {text}")) for text in statements]
    assert set(found) == {"run-1"} and plans
    assert all("SEARCH n USING" in text and "(id=?)" in text and "owner_kind=?" not in text for text in plans), plans


def noting(paths: list, read):
    """``read``, with each path it is given added to ``paths``."""
    def note_and_read(path):
        paths.append(path)
        return read(path)

    return note_and_read


@pytest.fixture
def validated(monkeypatch) -> list:
    """The skill files validated whole, in order."""
    from core import skill_scanning

    read: list = []
    monkeypatch.setattr(skill_scanning, "validate_skill_file", noting(read, skill_scanning.validate_skill_file))
    return read


def test_naming_the_skills_wanted_validates_only_those_and_picks_the_whole_reads_winner(  # noqa: F811
        alpha, workspace, monkeypatch, validated) -> None:
    from core import skill_resolution, skill_scanning

    for root in (workspace, alpha, alpha / ".threads" / "billing"):
        workflow_skill(root, INVOICE)
        workflow_skill(root, "unrelated")
    events: list = []
    monkeypatch.setattr(skill_resolution, "emit_product_event", lambda *args, **kwargs: events.append(args))
    connection = get_db()
    try:
        asked = {"thread_id": "billing", "project_id": "alpha", "workspace": workspace, "db": connection}
        whole = {row.name: row.path for row in resolve_effective_skills(**asked).included}
        assert events, "the agent's whole skill set is still recorded"
        events.clear()
        validated.clear()
        opened: list = []
        monkeypatch.setattr(skill_scanning, "plain_name", noting(opened, skill_scanning.plain_name))
        checked: list = []
        monkeypatch.setattr(skill_resolution, "system_skills_root", noting(checked, skill_resolution.system_skills_root))
        wanted = WantedSkills().naming({INVOICE})
        named = {row.name: row.path for row in resolve_effective_skills(**asked, wanted=wanted).included}
        assert {path.parent.name for path in validated} == {INVOICE} and len(validated) == 3 and not events
        opened.clear()
        resolve_effective_skills(**{**asked, "thread_id": "root"}, wanted=wanted.naming({CLOSE}))
    finally:
        connection.close()

    assert named == {INVOICE: whole[INVOICE]} and whole[INVOICE].is_relative_to(alpha / ".threads" / "billing")
    assert opened == [], "another agent of the same project opens the shared folders' files again"
    assert checked == [workspace], "the System files are checked again for another agent"


@pytest.mark.parametrize("line, plain", [
    ("name: invoice", "invoice"),
    ("name:   invoice  ", "invoice"),
    ("name: 'invoice'", None),
    ('name: "invoice\\u002dfollow"', None),
    ("name: invoice # ours", None),
    ("name: invoice\n  follow", None),
    ("name: invoice\n\n  follow", None),
    ("name: other\nname: invoice", None),
    ('name: other\n"name": invoice', None),
    ("title: invoice", None),
])
def test_a_name_is_read_without_parsing_only_when_the_parse_gives_the_same_one(tmp_path, line, plain) -> None:
    path = tmp_path / "SKILL.md"
    path.write_text(f"---\n{line}\ndescription: Say what is due.\n---\n\nname: in-the-body\n")

    assert plain_name(path) == plain
    assert plain is None or validate_skill_file(path).name == plain
