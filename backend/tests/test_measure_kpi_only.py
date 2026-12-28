"""A measures.yaml that declares no events of its own: accepted only as KPIs over recorded events.

The lane health measures read events CORSIA already records for every agent (the document health
events), so their file declares KPIs and nothing else. A file that declares neither stays refused.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from api.measurement_agent_kpis import read_own
from api.measurement_scope import resolve_grain
from infra.database import get_db
from infra.measure_registry import sync
from infra.measure_validation import Lines, load, validate
from tests.test_agent_kpi_api import fact
from tests.test_measure_registry import db as registry_db
from tests.test_measure_registry import own
from tests.test_measurement_api import _seed_thread

# Two of the lane's five health KPIs: one share over every post, one count over one refusal.
KPI_ONLY = """schema: corsia.measures/1
namespace: documents
kpis:
  posts_refused:
    title: Comment posts the server refused or failed
    unit: percent
    better: lower
    formula: share
    num: {event: document.comment.posted, attr: result, values: [refused, server_error]}
    target: 0
    review: 0.01
    min_n: 20
    alert: wake
  stale_saves:
    title: Stale saves refused
    unit: count
    better: lower
    formula: count
    num: {event: document.save.refused, where: {reason: [stale_base]}}
    target: 0
    review: 0
    min_n: 1
    alert: wake
"""

# The week of Jan 12 is complete and settled by Jan 20, so the daily job judges it.
NOW = datetime(2026, 1, 20, 9, tzinfo=timezone.utc)


def declared(text: str) -> tuple[str, list]:
    return validate(load(text), Lines(text))


def refusal(text: str) -> str:
    with pytest.raises(ValueError) as caught:
        validate(load(text), Lines(text))
    return str(caught.value)


def test_a_kpi_only_file_over_recorded_events_is_accepted() -> None:
    namespace, items = declared(KPI_ONLY)
    assert namespace == "documents"
    assert [(kind, name) for kind, name, _ in items] == [("kpi", "posts_refused"), ("kpi", "stale_saves")]


@pytest.mark.parametrize("events", ["events:", "events: {}"])
def test_an_empty_events_key_reads_like_no_key(events: str) -> None:
    assert declared(KPI_ONLY.replace("kpis:\n", f"{events}\nkpis:\n")) == declared(KPI_ONLY)


def test_a_file_with_no_events_and_no_kpis_is_refused() -> None:
    message = refusal("schema: corsia.measures/1\nnamespace: documents\n")
    assert "events must declare at least one event." in message
    assert "add events: <namespace>.<name> with attributes and dedupe" in message
    assert "add a kpi over a platform event such as document.comment.posted." in message


def line_of(text: str, needle: str) -> int:
    """The 1-based line the file puts ``needle`` on, which a refusal over it must name."""
    return next(index for index, row in enumerate(text.splitlines(), 1) if needle in row)


def test_each_refusal_names_the_line_it_read() -> None:
    text = "schema: corsia.measures/1\nnamespace: documents\nevents: {}\n"
    line = text.splitlines().index("events: {}") + 1
    assert refusal(text).startswith(f"measures.yaml line {line}: ")


@pytest.mark.parametrize("position", ["num", "den", "coverage.of", "num.match[0]", "coverage.of.match[0]"])
def test_an_operand_over_an_event_nobody_records_is_refused(position: str) -> None:
    text = KPI_ONLY.replace(
        "num: {event: document.comment.posted, attr: result, values: [refused, server_error]}",
        {
            "num": "num: {event: documents.posted}",
            "den": "den: {event: documents.posted}",
            "coverage.of": "coverage: {of: {event: documents.posted}, by: comment_id}",
            "num.match[0]": "num: {event: document.comment.posted, match: [{event: documents.posted, on: comment_id, mode: exists}]}",
            "coverage.of.match[0]": "coverage: {of: {event: document.comment.posted, match: [{event: documents.posted, on: comment_id, mode: exists}]}, by: comment_id}",
        }[position],
    )
    message = refusal(text)
    assert message.startswith(f"measures.yaml line {line_of(text, 'documents.posted')}: ")
    assert f"kpi posts_refused {position} names documents.posted," in message
    assert "which this file does not declare and CORSIA does not record;" in message
    assert "declare it under events: documents.<name> with attributes and dedupe" in message
    assert f"or point {position} at an event CORSIA records." in message


def test_an_operand_that_names_no_event_is_refused_with_its_position() -> None:
    text = KPI_ONLY.replace(
        "num: {event: document.save.refused, where: {reason: [stale_base]}}", "num: {cost_of: thread_ref}")
    line = line_of(text, "num: {cost_of")
    message = refusal(text)
    assert message.startswith(f"measures.yaml line {line}: ")
    assert "kpi stale_saves num names no event;" in message
    assert "declare events: documents.<name> with attributes and dedupe." in message


def test_a_kpi_only_file_syncs_and_reads_over_recorded_events(isolated_db, monkeypatch) -> None:
    """The whole path an owner takes: sync the file, then read its KPI from the project's rows."""
    monkeypatch.setattr("api.measurement_agent_kpis._repositories", lambda db, project: set())
    monkeypatch.setattr("core.agent_kpi_read.thread_workflow_owners", lambda owner, db: {})
    db = get_db()
    db.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES ('p','P','t','t')")
    _seed_thread(db, "owner", project_id="p", agent=True)
    _seed_thread(db, "worker", project_id="p")   # a post from another of the person's threads
    db.commit()
    result = sync(db, owner_thread_id="owner", path="/ws/.threads/owner/measures.yaml", text=KPI_ONLY)
    assert [item["status"] for item in result["items"]] == ["added", "added"]
    for index in range(16):
        fact(db, "document.comment.posted", 13, {"comment_id": f"ok{index}", "result": "ok"}, agent="worker")
    for index in range(4):
        fact(db, "document.comment.posted", 14, {"comment_id": f"bad{index}", "result": "server_error"}, agent="worker")
    fact(db, "document.save.refused", 13, {"artifact_id": "a1", "reason": "stale_base"})
    fact(db, "document.save.refused", 13, {"artifact_id": "a2", "reason": "file_gone"})   # not a stale save
    db.commit()
    db.close()
    posts = next(row for row in read_own("steve", "owner", resolve_grain("weeks", "UTC", now=NOW))["kpis"]
                 if row["name"] == "posts_refused")
    period = next(row for row in posts["periods"] if row["period"] == "2026-01-12")
    assert period["n"] == 20 and period["value"] == 0.2 and period["status"] == "ok"
    saves = next(row for row in read_own("steve", "owner", resolve_grain("weeks", "UTC", now=NOW))["kpis"]
                 if row["name"] == "stale_saves")
    assert next(row for row in saves["periods"] if row["period"] == "2026-01-12")["count"] == 1


# A file that declares a real event in the same namespace: it holds ``documents`` while its owner is live.
EVENTS_FILE = """schema: corsia.measures/1
namespace: documents
events:
  documents.posted:
    attributes: {comment_id: id}
    dedupe: [comment_id, run_id]
"""


def test_a_kpi_only_file_holds_no_namespace() -> None:
    """Holding comes from live event rows, so a KPI-only file neither claims its namespace nor loses it."""
    connection = registry_db()
    connection.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, lifecycle_state TEXT, archived_reason TEXT)")
    connection.executemany("INSERT INTO threads VALUES (?,'active',NULL)", [("owner",), ("other",), ("late",)])
    first = sync(connection, owner_thread_id="owner", path=own("owner"), text=KPI_ONLY)
    assert [item["status"] for item in first["items"]] == ["added", "added"]
    # Another live agent may still claim the namespace, since the KPI-only file holds none of it.
    sync(connection, owner_thread_id="other", path=own("other"), text=EVENTS_FILE)
    # The owner can still change its own KPIs, and takes nothing over from the live holder.
    changed = sync(connection, owner_thread_id="owner", path=own("owner"), text=KPI_ONLY.replace("min_n: 20", "min_n: 30"))
    assert [item["status"] for item in changed["items"]] == ["changed v1→v2", "unchanged"]
    assert "namespace_takeover" not in changed
    # A new KPI-only file in a namespace another live agent holds is accepted too.
    late = sync(connection, owner_thread_id="late", path=own("late"), text=KPI_ONLY)
    assert [item["status"] for item in late["items"]] == ["added", "added"]
    # The holder's event is untouched by either KPI-only sync.
    again = sync(connection, owner_thread_id="other", path=own("other"), text=EVENTS_FILE)
    assert [item["status"] for item in again["items"]] == ["unchanged"]


@pytest.mark.parametrize("events", ["[documents.posted]", "[]", "''", "0", "false"])
def test_an_events_key_of_the_wrong_type_is_refused(events: str) -> None:
    """Only a file with no events takes the KPI-only path, even when its KPIs would pass there."""
    text = KPI_ONLY.replace("kpis:\n", f"events: {events}\nkpis:\n")
    assert "events must declare at least one event." in refusal(text)