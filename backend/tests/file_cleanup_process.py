"""One process of a file cleanup restart test: ``python file_cleanup_process.py <database> <request>``.

``request`` is JSON; ``do`` names its steps, done in order in this one process, and the
answer is a list with one answer each. ``remove`` runs the cleanup and exits hard at ``stop``, the way
a killed process does: no ``finally``, no rollback, no close. ``look`` opens an
agent's Files list through its real route twice, so its repair after the first
answer is included, and reports what it showed. ``settle`` settles what is held.
The workspace comes from the environment, as it does for the product. Every entry counts
as listed by an earlier night, so one run can remove it.
"""

from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import sys
import time

STOPPED = 86  # an exit code nothing else uses

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]


def _stop(*_args, **_kwargs):
    os._exit(STOPPED)


def _stop_at(point: str) -> None:
    from core import file_cleanup_remove as remover, file_cleanup_start as starter

    if point == "one document read":
        read = starter._read

        def one_read_then_stop(*args):
            read(*args)
            _stop()

        starter._read = one_read_then_stop
    elif point == "documents read":
        starter.write_entry_keeps = _stop
    elif point == "keeps written":
        starter.activate = _stop
    elif point == "start recorded":
        starter.record_outcome_event = _stop
    elif point == "holding folder made":
        remover.atomic_rename_noreplace_at = _stop
    elif point == "moved":
        remover._unchanged = _stop
    elif point == "checked after the move":
        remover._record = _stop
    elif point == "recorded":
        remover._delete = _stop
    elif point == "attempt claimed":
        from jobs import file_cleanup_run

        file_cleanup_run._attempt = _stop
    elif point == "attempt recorded":
        from jobs import file_cleanup_run

        file_cleanup_run.find_warnings = _stop
    elif point == "half deleted":
        real = os.unlink

        def one_then_stop(*args, **kwargs):
            real(*args, **kwargs)
            _stop()

        os.unlink = one_then_stop
    else:
        raise ValueError(point)


def _remove(request: dict) -> dict:
    from core.file_cleanup import run_cleanup
    from infra.database import get_db

    _stop_at(request["stop"])
    report = run_cleanup(get_db(), now=datetime.fromisoformat(request["now"]))
    return {"removed": [str(path) for path in report.removed]}


def _settle(_request: dict) -> dict:
    from core.file_cleanup_remove import settle_held
    from infra.database import get_db

    report = settle_held(get_db())
    return {name: [str(path) for path in getattr(report, name)]
            for name in ("finished", "put_back", "held", "undeleted", "unread")}


def _look(request: dict) -> dict:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api import registry_pane
    from auth_fixtures import OWNER_TOKEN
    from infra.database import get_db

    app = FastAPI()
    app.include_router(registry_pane.router)
    with TestClient(app) as client:
        for _time in range(2):  # The repair runs after the first answer.
            answer = client.get(f"/api/threads/{request['thread']}/artifacts", params={"token": OWNER_TOKEN})
            answer.raise_for_status()
    listed, deleted = [], []
    pending = list(answer.json()["nodes"])
    while pending:
        node = pending.pop()
        pending += node.get("children") or []
        if node["kind"] == "removed":
            deleted.append(node["path"])
        elif node["kind"] == "artifact":
            listed.append(node["id"])
    db = get_db()
    return {
        "listed": listed, "deleted": deleted,
        "states": dict(db.execute("SELECT id, state FROM artifact_identities").fetchall()),
        "tasks": dict(db.execute(
            "SELECT l.artifact_id, n.state FROM plan_node_artifact_links l JOIN plan_nodes n ON n.id=l.node_id "
            "WHERE l.provenance='document.person_comment_task'").fetchall()),
    }


def _night(request: dict) -> dict:
    from infra.database import get_db
    from jobs import file_cleanup_run as run

    if stop := request.get("stop"):
        _stop_at(stop)
    if gate := request.get("gate"):
        original = run._attempt

        def wait_before_attempt(*args):
            Path(gate).touch()
            until = time.monotonic() + 60
            release = Path(gate + ".release")
            while not release.exists() and time.monotonic() < until:
                time.sleep(0.01)
            assert release.exists(), "the competing process did not release the attempt"
            return original(*args)

        run._attempt = wait_before_attempt
    run.run_once(get_db(), datetime.fromisoformat(request["now"]), recovery_only=request.get("recover", False),
                 everything=request.get("everything", False))
    return {}


def _message_then_stop(request: dict) -> None:
    from infra import message_link_keep
    from infra.database import get_db, write_transaction
    from infra.reply_not_visible_wake import _show_hidden_words
    from infra.queries import insert_message
    from infra.write_effects import after_commit

    db = get_db()
    message_link_keep.after_commit = lambda connection, _ignored: after_commit(connection, _stop)
    if message_id := request.get("flip"):
        with write_transaction(db, scope="test_message_flip") as connection:
            row = connection.execute("SELECT id,created_at FROM messages WHERE id=?", (message_id,)).fetchone()
            _show_hidden_words(connection, request["thread"], row)
    else:
        insert_message(request["thread"], "assistant", request["text"], {"turn_id": "test-turn", "for_user": True},
                       created_at=request["at"], db=db)


def main() -> None:
    from infra import config, database

    from core import file_cleanup_listed
    from tests.file_cleanup_helpers import all_listed

    file_cleanup_listed.first_listings = all_listed
    path = Path(sys.argv[1])
    config.DB_PATH = database.DB_PATH = path
    request = json.loads(sys.argv[2])
    steps = {"remove": _remove, "settle": _settle, "look": _look,
             "night": _night, "message_then_stop": _message_then_stop}
    print("ANSWER " + json.dumps([steps[step](request) for step in request["do"]]))


if __name__ == "__main__":
    main()
