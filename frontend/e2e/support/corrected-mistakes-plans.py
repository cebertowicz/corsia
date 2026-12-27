"""Finished work the corrected points name, in e2e-local's disposable database: a task, a step of a run, and a subagent's task.

Prints where each one opens, as the server's own query answers it."""
import json
import runpy
import sys

runpy.run_path("frontend/e2e/support/focus-outcomes.py")["assert_disposable_roots"]()
from api.measurement_corrected_mistakes import _SHOWN_IN_SQL
from infra.database import get_db, write_transaction
from plans import mutations, public, service

writer, researcher, helper = sys.argv[1:]
db = get_db()


def task(owner, title, **more):
    plan = service.ensure_plan("thread", owner, db=db)
    fields = {"kind": "task", "size": "S", **more}
    return service.add_node(plan.id, title=title, acceptance_criteria=f"{title} is ready to send", person_step=False, db=db, **fields).id


try:
    with write_transaction(db, scope="seed_corrected_mistakes_helper") as connection:
        connection.execute("UPDATE threads SET spawned_by=? WHERE id=?", (researcher, helper))
        public.rehome(helper, db=connection)
    letter = task(writer, "Q3 supplier letter")
    quotes = task(writer, "Quote comparison")
    run = task(writer, "Q3 reminder letter", kind="phase", size=None, workflow_ref="client-letters", workflow_version="v1")
    draft = task(writer, "Draft", parent_id=run, workflow_step="draft", difficulty="routine")
    task(writer, "Q4 supplier letter")
    handed = task(researcher, "Check the sources", spawn_kind="claude-code")
    service.transition_node(handed, "active", db=db)
    mutations.attach_spawned_thread(handed, helper, db=db)
    research = task(helper, "Delivery times research")
    with write_transaction(db, scope="seed_corrected_mistakes_finished") as connection:
        for node in (letter, quotes, draft, run, research, handed):
            service.touch_node(connection, node, state="accepted")
        for owner in (writer, researcher, helper):
            public.rebuild_plan_aggregates(connection, service.ensure_plan("thread", owner, db=connection).id)
    named = {"Q3 supplier letter": letter, "Quote comparison": quotes, "Q3 reminder letter": run, "Q3 reminder letter/Draft": draft, "Delivery times research": research}
    shown = {row["node_id"]: dict(row) for row in db.execute(_SHOWN_IN_SQL, {"nodes": json.dumps(list(named.values()))})}
    print(json.dumps({name: shown[node] for name, node in named.items()}))
finally:
    db.close()
