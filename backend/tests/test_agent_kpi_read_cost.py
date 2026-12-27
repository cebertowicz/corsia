"""The agent-KPI read does work for what each KPI reads, not for everything the agent recorded (#3210)."""
from __future__ import annotations

import pytest

import api.measurement_agent_kpis as route
from core.kpi_thread_cost import thread_costs
from tests.test_agent_kpi_api import client, definition, fact, item, period, read, stored  # noqa: F401 (fixture)
from tests.test_kpi_cost_of import ledger  # noqa: F401 (fixture)


def _two_kpis(db, path) -> None:
    for name in ("demo.done", "demo.other"):
        definition(db, path, "event", name, {"attributes": {}})
        definition(db, path, "kpi", f"count {name}", {"formula": "count", "min_n": 1, "num": {"event": name}})


def _push(db, number: int) -> None:
    fact(db, "github.push", 6, {"repo": "org/repo", "head_sha": str(number)}, source="github", agent=None, project=None)


def test_a_kpi_is_only_given_the_events_it_names(client, monkeypatch) -> None:  # noqa: F811
    http, path = client
    db = route.get_db()
    _two_kpis(db, path)
    for day in (5, 6, 7):
        fact(db, "demo.done", day, {})
    fact(db, "demo.other", 6, {})
    db.commit()
    db.close()
    real, given = route.prepare, []

    def watched(spec, events):
        given.append((spec["num"]["event"], sorted(event.name for event in events)))
        return real(spec, events)

    monkeypatch.setattr(route, "prepare", watched)
    result = read(http)
    assert sorted(given) == [("demo.done", ["demo.done"] * 3), ("demo.other", ["demo.other"])]
    assert (period(result, "count demo.done")["value"], period(result, "count demo.other")["value"]) == (3, 1)


def test_a_kpis_event_names_are_not_worked_out_again_for_every_event(client, monkeypatch) -> None:  # noqa: F811
    http, path = client
    db = route.get_db()
    # A built-in event: no measures file declares it, so only the formula names it.
    definition(db, path, "kpi", "pushes", {"formula": "count", "min_n": 1, "num": {"event": "github.push"}})
    _push(db, 0)
    db.commit()
    real, calls = route.event_names, []

    def counted(spec):
        calls.append(1)
        return real(spec)

    monkeypatch.setattr(route, "event_names", counted)
    read(http)
    with_one_event = len(calls)
    for number in range(1, 40):
        _push(db, number)
    db.commit()
    db.close()
    calls.clear()
    assert period(read(http), "pushes")["value"] == 40
    assert len(calls) == with_one_event


@pytest.mark.parametrize("summary", ["false", "true"])
def test_only_threads_a_returned_period_counts_are_priced(client, ledger, monkeypatch, summary) -> None:  # noqa: F811
    http, path = client
    definition(ledger, path, "event", "demo.review", {"attributes": {}})
    definition(ledger, path, "kpi", "cost", {"formula": "ratio", "min_n": 1,
               "num": {"event": "demo.review", "cost_of": "worker"}, "den": {"event": "demo.review"}})
    stored(ledger, "demo.review", "years-ago", "2024-01-05T12:00:00+00:00", {"worker": "w1"})
    fact(ledger, "demo.review", 14, {"worker": "w2"})
    ledger.commit()
    asked = []

    def watched(db, user_id, thread_ids):
        asked.append(set(thread_ids))
        return thread_costs(db, user_id, thread_ids)

    monkeypatch.setattr(route, "thread_costs", watched)
    row = item(read(http, summary=summary), "cost")
    last_week = row["last_complete"] if summary == "true" else row["periods"][-2]
    assert asked == [{"w2"}]
    assert last_week["value"] == pytest.approx(thread_costs(ledger, "steve", ["w2"])["w2"])


def test_version_labels_still_count_every_event_the_kpis_file_declares(client) -> None:  # noqa: F811
    """A version seen only on another event of the same file keeps its label on this KPI."""
    http, path = client
    db = route.get_db()
    definition(db, path, "event", "demo.done", {"attributes": {}})
    definition(db, path, "event", "demo.other", {"attributes": {}})
    db.execute("UPDATE measure_definitions SET version_attr='version'")
    definition(db, path, "kpi", "done", {"formula": "count", "min_n": 1, "num": {"event": "demo.done"}})
    fact(db, "demo.done", 6, {"version": "b"})
    fact(db, "demo.other", 5, {"version": "a"})
    db.commit()
    db.close()
    assert [entry["version"] for entry in item(read(http), "done")["versions"]] == ["a", "b"]
