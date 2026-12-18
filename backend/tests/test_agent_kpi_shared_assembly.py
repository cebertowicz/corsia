"""The route's per-KPI read and ``evaluate`` finish in one assembly, so they cannot drift (#3210).

``KpiRead.value`` serves every period and version of the agent-KPI route from buckets made once;
``evaluate`` is the reference the formula tests exercise. Both call ``assemble``, and this pins that
they return the same result for every shape the route's fast path accepts.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.agent_kpi_eval import ActivityIndex, KpiRead
from core.agent_kpi_formula import evaluate, prepare, unfit
from core.agent_kpi_operands import Event
from core.workflow_builtin_operands import Value

START = datetime(2026, 1, 5, tzinfo=timezone.utc)
WINDOWS = [(START + timedelta(days=7 * n), START + timedelta(days=7 * (n + 1))) for n in range(3)]
DAYS = [(start.date(), end.date()) for start, end in WINDOWS]
VERSIONS = (None, "v1", "")


def _rows() -> list[Event]:
    """A small store with versions, repeats, a day attribute, a withdrawn pick and a cross-period key."""
    rows: list[Event] = []
    for number in range(16):
        ts = START + timedelta(days=number, hours=number % 5)
        rows.append(Event(
            "demo.done", ts,
            {"id": f"i{number % 6}", "kind": "a" if number % 3 else "b", "usd": number, "rev": number,
             "day": (ts.date() - timedelta(days=number % 2)).isoformat(), "th": f"t{number % 4}",
             "_declared_by_owner": number % 4 != 0},
            None, "v1" if number % 3 == 0 else ("" if number % 3 == 1 else "v2"),
            ("Observed", "Self-reported", "Imported")[number % 3]))
        rows.append(Event("demo.all", ts, {"id": f"i{number % 6}", "usd": number % 5}, None,
                          "v1" if number % 2 else "", "Self-reported"))
    rows.append(Event("demo.done", START - timedelta(days=9), {"id": "old", "usd": 7, "day": "not-a-date"},
                      None, "v1", "Self-reported"))
    return rows


SPECS = {
    "count": {"formula": "count", "min_n": 1, "num": {"event": "demo.done"}},
    "count distinct": {"formula": "count", "min_n": 1, "num": {"event": "demo.done", "distinct": "id"}},
    "count where": {"formula": "count", "min_n": 2, "num": {"event": "demo.done", "where": {"kind": "a"}}},
    "count unmet": {"formula": "count", "min_n": 1, "num": {"event": "demo.never"}},
    "count with coverage": {"formula": "count", "min_n": 1, "num": {"event": "demo.done", "where": {"kind": "b"}},
                            "coverage": {"by": "id", "of": {"event": "demo.all"}}},
    "count with labelled coverage": {"formula": "count", "min_n": 1, "num": {"event": "demo.done"},
                                     "coverage": {"by": "id", "of": {"event": "demo.all"},
                                                  "labelled": {"event": "demo.done", "where": {"kind": "a"}}}},
    "count cost_of": {"formula": "count", "min_n": 1, "num": {"event": "demo.done", "cost_of": "th"}},
    "ratio": {"formula": "ratio", "min_n": 1, "num": {"event": "demo.done"}, "den": {"event": "demo.all"}},
    "ratio sum": {"formula": "ratio", "min_n": 1, "num": {"event": "demo.done", "sum": "usd"},
                  "den": {"event": "demo.all", "distinct": "id"}},
    "share": {"formula": "share", "min_n": 1, "num": {"event": "demo.done", "attr": "kind", "values": ["a"]}},
    "percentile": {"formula": "percentile", "min_n": 1, "num": {"event": "demo.done", "attr": "usd", "p": 50}},
    "latest pick": {"formula": "count", "min_n": 1, "num": {"event": "demo.done", "latest": ["id"], "order": "rev"}},
    "match": {"formula": "count", "min_n": 1,
              "num": {"event": "demo.done", "match": [{"event": "demo.all", "on": "id", "mode": "exists"}]}},
    "level": {"formula": "level", "min_n": 1, "num": {"event": "demo.done", "sum": "usd", "per": ["id"]}},
    "level by day": {"formula": "level", "min_n": 1,
                     "num": {"event": "demo.done", "sum": "usd", "per": ["id"], "day": "day"}},
    "rate_per_run": {"formula": "rate_per_run", "min_n": 1, "num": {"builtin": "corrections"}},
}
BUILTINS = {
    "rate_per_run": {"corrections": Value(4, 4), "runs": Value(10, 10, 1)},
}
COSTS = {"t0": 1.5, "t1": None, "t2": 0.25}


@pytest.mark.parametrize("label", sorted(SPECS))
def test_the_route_read_returns_what_evaluate_returns(label):
    spec = SPECS[label]
    assert unfit(spec) is None, "every shape here is one the route serves from KpiRead"
    events = _rows()
    selected = prepare(spec, events)
    read = KpiRead(spec, WINDOWS, DAYS, selected, ActivityIndex(events))
    builtins = BUILTINS.get(label, {})
    compared = 0
    for index, (start, end) in enumerate(WINDOWS):
        for version in VERSIONS:
            expected = evaluate(spec, events, start, end, version, builtins=builtins, selected=selected,
                                thread_costs=COSTS, days=DAYS[index])
            got = read.value(index, version, builtins=builtins, thread_costs=COSTS, days=DAYS[index])
            assert got == expected, f"{label}: period {index}, version {version!r}"
            compared += 1
    assert compared == len(WINDOWS) * len(VERSIONS)


def test_the_two_agree_on_the_answers_given_before_any_row_is_read():
    spec = SPECS["level by day"]
    events = _rows()
    read = KpiRead(spec, WINDOWS, DAYS, prepare(spec, events), ActivityIndex(events))
    assert read.value(0, None, days=None) == evaluate(spec, events, *WINDOWS[0]), "a day-reading level needs the days"
    assert read.value(0, None, days=None)["status"] == "not tracked"

    spec = SPECS["rate_per_run"]
    blocked = {"corrections": Value(None, 0, 0, "the corrections ledger is unavailable"), "runs": Value(3, 3)}
    read = KpiRead(spec, WINDOWS, DAYS, prepare(spec, events), ActivityIndex(events))
    assert read.value(1, "v1", builtins=blocked) == evaluate(spec, events, *WINDOWS[1], "v1", builtins=blocked)
    assert read.value(1, "v1", builtins=blocked)["reason"] == "the corrections ledger is unavailable"

