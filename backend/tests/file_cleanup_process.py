"""One process of a file cleanup restart test: ``python file_cleanup_process.py <database> <request>``.

``request`` is JSON; ``do`` names its steps, done in order in this one process, and the
answer is a list with one answer each. ``remove`` runs the cleanup and exits hard at ``stop``, the way
a killed process does: no ``finally``, no rollback, no close. ``look`` opens an
agent's Files list through its real route twice, so its repair after the first
answer is included, and reports what it showed. ``settle`` settles what is held.
The workspace comes from the environment, as it does for the product.
"""

from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import sys

STOPPED = 86  # an exit code nothing else uses

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]


def _stop(*_args, **_kwargs):
    os._exit(STOPPED)


def _stop_at(point: str) -> None:
    from core import file_cleanup_remove as remover

    if point == "holding folder made":
        remover.atomic_rename_noreplace_at = _stop
    elif point == "moved":
        remover._unchanged = _stop
    elif point == "checked after the move":
        remover._record = _stop
    elif point == "recorded":
        remover._delete = _stop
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
            for name in ("finished", "put_back", "held", "left_alone", "unread")}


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


def main() -> None:
    from infra import config, database

    path = Path(sys.argv[1])
    config.DB_PATH = database.DB_PATH = path
    request = json.loads(sys.argv[2])
    steps = {"remove": _remove, "settle": _settle, "look": _look}
    print("ANSWER " + json.dumps([steps[step](request) for step in request["do"]]))


if __name__ == "__main__":
    main()
