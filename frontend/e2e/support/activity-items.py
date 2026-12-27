"""Raise, reword and close the person's Activity items in e2e-local's disposable database, as their agent would."""
import json
import runpy
import sys
import uuid
from pathlib import Path

assert_disposable_roots = runpy.run_path(str(Path(__file__).with_name("focus-outcomes.py")))["assert_disposable_roots"]
from infra.database import write_transaction
from plans import decisions, public

PROVENANCE = "e2e activity items"


def raise_decision(db, plan, actor, source, fields):
    """Draft, review and raise one decision."""
    def step(call, *args, **kwargs):
        return call(*args, mutation_id=uuid.uuid4().hex, actor=actor, provenance=PROVENANCE, db=db, **kwargs).result["decision"]

    drafted = step(decisions.draft, plan, source_node_id=source, **fields)
    reviewed = step(decisions.parent_review, drafted["id"], expected_revision=drafted["revision"])
    return step(decisions.raise_to_user, drafted["id"], expected_revision=reviewed["revision"])["id"]


def main(verb, thread, payload):
    """Run one verb for the thread's agent and return the keys it made."""
    with write_transaction(None, scope="e2e_activity_items") as db:
        owner = db.execute("SELECT user_id, project_id FROM threads WHERE id=?", (thread,)).fetchone()
        actor = public.PlanActor(thread, owner["user_id"], owner["project_id"])
        plan = public.ensure_current_plan(actor=actor, db=db)["plan"]["id"]

        def mutate(operation, params):
            return public.mutate(plan, operation, params, actor=actor, provenance=PROVENANCE, mutation_id=uuid.uuid4().hex, db=db)

        def newest(title):
            return db.execute("SELECT id FROM plan_nodes WHERE plan_id=? AND title=? ORDER BY rowid DESC", (plan, title)).fetchone()["id"]

        if verb == "raise":
            mutate("add", {"title": "Move the savings", "acceptance_criteria": "Moved", "size": "XS", "intent": "Move the savings"})
            source = newest("Move the savings")
            keys = {}
            for name, task in payload.get("tasks", {}).items():
                mutate("add", {"title": task["title"], "description": task["description"], "acceptance_criteria": "Done", "size": "XS",
                               "assignee": "user", "intent": "Finish the errand"})
                keys[name] = f"task:{newest(task['title'])}"
            for name, fields in payload.get("decisions", {}).items():
                keys[name] = f"decision:{raise_decision(db, plan, actor, source, fields)}"
            return keys
        if verb == "reword":
            node = payload["key"].removeprefix("task:")
            revision = db.execute("SELECT revision FROM plan_nodes WHERE id=?", (node,)).fetchone()["revision"]
            mutate("edit", {"node_id": node, "expected_revision": revision, "description": payload["description"]})
            return {}
        raise SystemExit(f"unknown verb {verb}")


if __name__ == "__main__":
    assert_disposable_roots()
    print(json.dumps(main(sys.argv[1], sys.argv[2], json.loads(sys.argv[3]))))
