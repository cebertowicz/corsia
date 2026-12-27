"""Lifecycle and matching for the shipped outside-PR screen."""
import json
from contextlib import contextmanager
from dataclasses import replace

import pytest

from events import connectors, observe_rules, rule_declarations, rule_runs, rules
from events.connectors.github_screen import install
from infra.conductor import set_project_conductor
from infra.database import get_db, write_transaction
from infra.measure_registry import REGISTRY
from tests.event_routing_helpers import mk_thread


def _rows(db, table, where, args):
    return [dict(r) for r in db.execute(f"SELECT * FROM {table} WHERE {where} ORDER BY id", args)]


def _assert_rule_ids(rows):
    key = install._key("screen-project")
    ids = {row["id"] for row in rows}
    assert {key + suffix for suffix in ("_opened", "_synchronize", "_start")} <= ids
    assert {key + "_triage_" + suffix for suffix in ("issue_opened", "issue_comment_created",
            "issue_comment_edited", "pr_comment_created", "pr_comment_edited", "review_submitted",
            "review_edited", "start")} <= ids
    assert len(ids) == 11


def test_designation_installs_screen_and_observe_sync_preserves_it(isolated_db, tmp_path, monkeypatch):
    mk_thread("screen-owner", project_id="screen-project")
    db = get_db()
    db.execute("INSERT INTO projects (id,name,created_at,updated_at) VALUES ('screen-project','Screen','t','t')")
    db.commit()
    monkeypatch.setattr(install, "tracked_github_repositories", lambda project: ["example/repo"])
    monkeypatch.setattr(install, "owner_root", lambda owner, project, conn: tmp_path / owner)
    assert set_project_conductor("screen-project", "screen-owner", db=db)
    rows = _rows(db, "event_rules", "origin=? AND scope=?", (install.origin(), "project:screen-project"))
    schedules = _rows(db, "automation_schedules", "id=?", (install._key("screen-project") + "_script",))
    _assert_rule_ids(rows)
    assert len(schedules) == 1
    observe_rules.sync_shipped_rules(db)
    assert rows == _rows(db, "event_rules", "origin=? AND scope=?", (install.origin(), "project:screen-project"))
    assert schedules == _rows(db, "automation_schedules", "id=?", (install._key("screen-project") + "_script",))


def test_screen_reconciles_full_set_and_conductor_changes(isolated_db, tmp_path, monkeypatch):
    mk_thread("screen-owner", project_id="screen-project")
    mk_thread("screen-new-owner", project_id="screen-project")
    db = get_db()
    db.execute("INSERT INTO projects (id,name,created_at,updated_at) VALUES ('screen-project','Screen','t','t')")
    db.commit()
    REGISTRY.reset()
    repos = []
    monkeypatch.setattr(install, "tracked_github_repositories", lambda project: list(repos))
    monkeypatch.setattr(install, "owner_root", lambda owner, project, conn: tmp_path / owner)
    assert set_project_conductor("screen-project", "screen-owner", db=db)
    install.sync(db, "screen-project")
    assert not _rows(db, "event_rules", "origin=? AND scope=?", (install.origin(), "project:screen-project"))

    repos.extend(["example/one", "example/two"])
    install.sync(db, "screen-project")
    scope = "project:screen-project"
    rows = _rows(db, "event_rules", "origin=? AND scope=?", (install.origin(), scope))
    schedules = _rows(db, "automation_schedules", "id=?", (install._key("screen-project") + "_script",))
    _assert_rule_ids(rows)
    assert len(schedules) == 1
    assert {r["action"] for r in rows} == {"run_script", "start_worker"}
    assert all(r["created_by"] == "screen-owner" and r["to"] == "thread:screen-owner" for r in rows)
    for row in rows:
        assert json.loads(row["match"])[0] == {"field": "repo", "op": "in", "value": repos}
        if row["action"] == "start_worker":
            assert rules.matches(rules.from_row(row), {"repo": "example/one"})
            assert not rules.matches(rules.from_row(row), {"repo": "example/other"})
        if row["action"] == "run_script":
            rule = rules.from_row(row)
            assert rules.matches(rule, {"repo": "EXAMPLE/ONE", "author_origin": "outside"})
            assert not rules.matches(rule, {"repo": "example/one", "author_origin": "inside"})
            assert not rules.matches(rule, {"repo": "example/other", "author_origin": "outside"})
    namespace = install._namespace("screen-project")
    assert rule_declarations.declared_event(db, namespace, "pr_staged")[1].owner == "screen-owner"
    folder = tmp_path / "screen-owner" / "github-screen" / install._key("screen-project")
    assert not (folder / "config.json").exists()
    assert (folder / "stage.py").read_bytes() == (install.PACKAGE / "stage.py").read_bytes()
    install.sync(db, "screen-project")
    assert rows == _rows(db, "event_rules", "origin=? AND scope=?", (install.origin(), scope))
    assert schedules == _rows(db, "automation_schedules", "id=?", (install._key("screen-project") + "_script",))

    assert set_project_conductor("screen-project", "screen-new-owner", db=db)
    install.sync(db, "screen-project")
    rows = _rows(db, "event_rules", "origin=? AND scope=?", (install.origin(), scope))
    _assert_rule_ids(rows)
    assert all(r["created_by"] == "screen-new-owner" and r["to"] == "thread:screen-new-owner" for r in rows)
    schedule = _rows(db, "automation_schedules", "id=?", (install._key("screen-project") + "_script",))[0]
    assert schedule["thread_id"] == schedule["created_by_actor"] == "screen-new-owner"
    assert rule_declarations.declared_event(db, namespace, "pr_staged")[1].owner == "screen-new-owner"
    manifest = connectors.get_manifest("github")
    monkeypatch.setitem(connectors._REGISTRY, "github", replace(manifest, version="2"))
    install.sync(db, "screen-project")
    _assert_rule_ids(_rows(db, "event_rules", "origin=? AND scope=?", ("rule_set:github@2", scope)))
    with pytest.raises(RuntimeError):
        with write_transaction(db, scope="test_screen_rollback"):
            assert set_project_conductor("screen-project", None, db=db)
            _assert_rule_ids(_rows(db, "event_rules", "origin=? AND scope=?", (install.origin(), scope)))
            raise RuntimeError("roll back designation")
    assert rule_declarations.declared_event(db, namespace, "pr_staged")[1].owner == "screen-new-owner"
    _assert_rule_ids(_rows(db, "event_rules", "origin=? AND scope=?", (install.origin(), scope)))
    repos.clear()
    install.sync(db, "screen-project")
    assert not _rows(db, "event_rules", "origin=? AND scope=?", (install.origin(), scope))
    assert not _rows(db, "automation_schedules", "id=?", (install._key("screen-project") + "_script",))
    assert rule_declarations.declared_event(db, namespace, "pr_staged") is None


def test_retiring_the_screen_settles_its_waiting_script_runs_and_nothing_else(isolated_db, tmp_path, monkeypatch):
    mk_thread("screen-owner", project_id="screen-project")
    db = get_db()
    db.execute("INSERT INTO projects (id,name,created_at,updated_at) VALUES ('screen-project','Screen','t','t')")
    db.commit()
    monkeypatch.setattr(install, "tracked_github_repositories", lambda project: ["example/repo"])
    monkeypatch.setattr(install, "owner_root", lambda owner, project, conn: tmp_path / owner)
    assert set_project_conductor("screen-project", "screen-owner", db=db)
    key = install._key("screen-project")
    for suffix, writer, outcome, run_input, identity in (
            ("_opened", "screen-owner", "queued", "{}", None),
            ("_opened", "earlier-owner", "queued", "{}", None),
            ("_triage_issue_opened", "screen-owner", "ran", None, None),
            ("_synchronize", "screen-owner", "running", None, None),
            ("_start", "screen-owner", "queued", "{}", "request-1")):
        db.execute("INSERT INTO event_route_decisions (at,event_id,connector,event_type,watch_event,rule_id,"
                   "thread_id,outcome,via,run_input,request_identity) "
                   "VALUES ('t','e','github','pr.opened','pr.opened',?,?,?,'rule',?,?)",
                   (key + suffix, writer, outcome, run_input, identity))
    db.commit()
    assert set_project_conductor("screen-project", None, db=db)
    assert not db.execute("SELECT 1 FROM event_rules WHERE id LIKE ?", (key + "%",)).fetchone()
    skipped = ("skipped", rule_runs.TURNED_OFF, None)
    assert [tuple(row) for row in db.execute(
        "SELECT outcome, reason, run_input FROM event_route_decisions ORDER BY id")] == [
        skipped, skipped, ("ran", None, None), ("running", None, None), ("queued", None, "{}")]


def test_retiring_a_deep_backlog_settles_a_batch_to_a_transaction(isolated_db, tmp_path, monkeypatch):
    mk_thread("screen-owner", project_id="screen-project")
    db = get_db()
    db.execute("INSERT INTO projects (id,name,created_at,updated_at) VALUES ('screen-project','Screen','t','t')")
    db.commit()
    monkeypatch.setattr(install, "tracked_github_repositories", lambda project: ["example/repo"])
    monkeypatch.setattr(install, "owner_root", lambda owner, project, conn: tmp_path / owner)
    assert set_project_conductor("screen-project", "screen-owner", db=db)
    key = install._key("screen-project")
    for suffix, writer, waiting in (("_opened", "screen-owner", 5), ("_opened", "earlier-owner", 2),
                                    ("_triage_issue_opened", "screen-owner", 3)):
        for _ in range(waiting):
            db.execute("INSERT INTO event_route_decisions (at,event_id,connector,event_type,watch_event,rule_id,"
                       "thread_id,outcome,via,run_input) "
                       "VALUES ('t','e','github','pr.opened','pr.opened',?,?,'queued','rule','{}')",
                       (key + suffix, writer))
    db.commit()

    monkeypatch.setattr(rule_runs, "SETTLE_LIMIT", 2)
    sizes, stranded, retired = [], [], []
    count = "SELECT COUNT(*) FROM event_route_decisions WHERE outcome='skipped'"
    real, real_retire = install.write_transaction, install._retire_declaration

    @contextmanager
    def watched(conn, *, scope):
        with real(conn, scope=scope) as connection:
            before = connection.execute(count).fetchone()[0]
            yield connection
            sizes.append(connection.execute(count).fetchone()[0] - before)
            stranded.append(connection.execute(
                "SELECT COUNT(*) FROM event_route_decisions d WHERE d.outcome='queued' AND NOT EXISTS "
                "(SELECT 1 FROM event_rules r WHERE r.id=d.rule_id)").fetchone()[0])

    monkeypatch.setattr(install, "write_transaction", watched)
    monkeypatch.setattr(install, "_retire_declaration",
                        lambda *args: (retired.append(args[1]), real_retire(*args)))

    assert set_project_conductor("screen-project", None, db=db)

    assert sizes == [2, 2, 2, 2, 2, 0]
    assert stranded == [0] * 6
    assert retired == ["screen-project"]
    assert not db.execute("SELECT 1 FROM event_rules WHERE id LIKE ?", (key + "%",)).fetchone()
    assert not db.execute("SELECT 1 FROM automation_schedules WHERE id LIKE ?", (key + "%",)).fetchone()
    assert [tuple(row) for row in db.execute(
        "SELECT outcome, reason, run_input FROM event_route_decisions")] == [
        ("skipped", rule_runs.TURNED_OFF, None)] * 10
