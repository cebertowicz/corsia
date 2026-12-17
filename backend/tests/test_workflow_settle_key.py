"""The ``settle`` step key: validated in a skill's definition and carried to the step node."""

from __future__ import annotations

import json
import subprocess

import pytest

from core.skill_validation import validate_skill_bundle
from plans import service
from tests.skill_sidecar_helpers import POINTER

_SKILL = f"---\nname: settle-test\ndescription: Settle key test\n{POINTER}---\n## Review\nReview it.\n"


def _validate(steps: str):
    sidecar = f"handler: {{kind: instruction}}\nworkflow:\n  steps:\n{steps}"
    return validate_skill_bundle(_SKILL, {"corsia.yaml": sidecar})


def test_settle_is_accepted_on_a_reviewer_step():
    assert _validate("      - {id: review, by: reviewer, settle: some-name}\n").ok


@pytest.mark.parametrize(
    ("steps", "message"),
    [
        (
            "      - {id: review, by: agent, settle: some-name}\n",
            "settle is only allowed on a step with by: reviewer",
        ),
        (
            "      - {id: review, settle: some-name}\n",
            "settle is only allowed on a step with by: reviewer",
        ),
        (
            "      - {id: review, by: reviewer, workflow: other, settle: some-name}\n",
            "settle can't be set on a step that runs a workflow",
        ),
        (
            "      - {id: review, by: reviewer, settle: ''}\n",
            "settle must be a non-empty string",
        ),
    ],
)
def test_settle_refusals(steps, message):
    result = _validate(steps)

    assert not result.ok
    assert any(message in error for error in result.errors)


@pytest.mark.asyncio
async def test_settle_reaches_the_step_node_from_a_real_skill(isolated_db, tmp_path, monkeypatch):
    """A skill directory resolves through effective_workflows and creates a node carrying its settle."""

    from infra.database import get_db
    from infra.db_fts import _init_messages_fts
    from infra.input_admission import accept_thread_input
    from tests.event_routing_helpers import mk_session
    from tests.plan_execution_helpers import execute_as, open_turn, registry_of
    from tools import workflow_task_fields
    from tools.plans import PlanReadTool, PlanUpdateTool

    workspace = tmp_path / "workspace"
    skill = workspace / "skills" / "settle-test" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(_SKILL, encoding="utf-8")
    (skill.parent / "corsia.yaml").write_text(
        "handler: {kind: instruction}\nworkflow:\n  steps:\n"
        "    - {id: review, required: true, check: Verdict posted, by: reviewer, settle: some-name,"
        " instruction: '## Review', difficulty: {default: standard}}\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "init", "-q"], cwd=workspace, check=True)
    subprocess.run(["git", "add", "."], cwd=workspace, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "Add skill"],
        cwd=workspace, check=True,
    )
    monkeypatch.setattr(workflow_task_fields.config, "WORKSPACE", workspace)
    thread_id = mk_session("settle-key")
    db = get_db()
    try:
        plan = service.ensure_plan("thread", thread_id, db=db)
        _init_messages_fts(db)
        accept_thread_input(
            thread_id, role="user", content="Review the change.", intent="apply_now",
            message_id="settle-key-authority", db=db,
        )
        identity = open_turn(db, thread_id)
    finally:
        db.close()
    registry = registry_of(PlanUpdateTool(), PlanReadTool())
    work = json.loads(await execute_as(
        registry, identity, thread_id, "plan_update",
        {"plan_id": plan.id, "mutation_id": "work", "operation": "add",
         "params": {"kind": "phase", "title": "Work", "acceptance_criteria": "Work done"}},
    ))["node"]
    result = json.loads(await execute_as(
        registry, identity, thread_id, "plan_update",
        {"plan_id": plan.id, "mutation_id": "phase", "operation": "add",
         "params": {"kind": "phase", "title": "Run it", "acceptance_criteria": "Run recorded",
                    "workflow_ref": "settle-test", "size": "M", "parent_id": work["id"],
                    "deliverable": "The review"}},
    ))

    db = get_db()
    try:
        from plans.workflow_fields import creation_payload

        created = creation_payload(db, result["steps"][0]["id"])
        assert (created["workflow_by"], created["workflow_settle"]) == ("reviewer", "some-name")
    finally:
        db.close()
