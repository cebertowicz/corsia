"""Which event rules a script's approval covers: one fingerprint per rule, read from its stored row.

A ``run_script`` rule can start an approved script, and outside data comes in
with that run. The person approves a script with saved items once, so the
approval names the rules that may start it with those items: each rule's id
and a fingerprint of its stored columns (``event_rules``), read as stored.
``"match"`` is its stored JSON text, never parsed and re-serialised. ``enabled``,
``note``, ``mode``, ``origin``, ``authority_ref`` and the timestamps are left out,
so turning a rule off and on doesn't change it.

:func:`rules_hash` is what the approval panel loads and sends back with the
person's decision; ``script_decisions.decide`` compares it inside its write.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable

from automation.schedules import Schedule
from events.connectors import readable_many
from infra.delegation_scope import scope_label
from infra.queries import get_thread

_COLUMNS = 'id, kind, scope, connector, event_type, "match", action, "to", created_by, script_id'
#: The name of the chat that wrote the rule, for the panel only; never part of the fingerprint.
_WRITER = ", writer.title"
#: Each schedule's ``((rule_id, fingerprint), shown)`` pairs; ``shown`` is None unless the panel asked for it.
_Read = dict[str, list[tuple[tuple[str, str], dict | None]]]


def _fingerprint(row: sqlite3.Row | tuple) -> str:
    return hashlib.sha256(json.dumps(list(tuple(row)), separators=(",", ":")).encode("utf-8")).hexdigest()


def bindings_for(schedule_ids: Iterable[str], db: sqlite3.Connection) -> dict[str, list[tuple[str, str]]]:
    """Each schedule's enabled ``run_script`` rules as ``(rule_id, fingerprint)``, sorted by id, in one query."""
    read = _read(schedule_ids, db, "")
    return {schedule_id: [binding for binding, _ in rules] for schedule_id, rules in read.items()}


def panel_rules(schedule_ids: Iterable[str], db: sqlite3.Connection) -> _Read:
    """Each schedule's bindings as :func:`bindings_for` reads them, each with what the panel shows of the rule:
    its connector, event type, match tests and the name of the chat that wrote it. Sources batch their label reads."""
    return _read(schedule_ids, db, _WRITER)


def _read(schedule_ids: Iterable[str], db: sqlite3.Connection, extra: str) -> _Read:
    ids = sorted(set(schedule_ids))
    found: _Read = {schedule_id: [] for schedule_id in ids}
    if not ids:
        return found
    columns = ', '.join(f'event_rules.{column.strip()}' for column in _COLUMNS.split(',')) if extra else _COLUMNS
    join = ' LEFT JOIN threads AS writer ON writer.id=event_rules.created_by' if extra else ''
    rows = db.execute(
        f"SELECT {columns}{extra} FROM event_rules{join} WHERE action='run_script' AND enabled=1 "
        f"AND script_id IN ({','.join('?' * len(ids))}) ORDER BY event_rules.id",
        ids,
    ).fetchall()
    tests_by_row = [_tests(row[5]) for row in rows] if extra else []
    labels = readable_many([(row[3], row[4], (test['field'] for test in tests), _values(tests))
                            for row, tests in zip(rows, tests_by_row)], db) if extra else []
    for index, row in enumerate(rows):
        stored = tuple(row)[:10]
        shown = {"connector": stored[3], "event_type": stored[4], "match": tests_by_row[index],
                 "written_by": tuple(row)[10], **labels[index]} if extra else None
        found[stored[9]].append(((stored[0], _fingerprint(stored)), shown))
    return found


def _tests(match: str | None) -> list[dict]:
    return [{"field": test.get("field"), "op": test.get("op"), "value": test.get("value")}
            for test in json.loads(match or "[]")]


def _values(tests: list[dict]) -> dict[str, list]:
    """Each tested fact's values, a list test's one by one, for the source to name in words."""
    values: dict[str, list] = {}
    for test in tests:
        tested = test["value"] if isinstance(test["value"], list) else [test["value"]]
        values.setdefault(test["field"], []).extend(value for value in tested if isinstance(value, (str, int)))
    return values


def script_rule_bindings(schedule_id: str, db: sqlite3.Connection) -> list[tuple[str, str]]:
    """The schedule's enabled ``run_script`` rules as ``(rule_id, fingerprint)``, sorted by id."""
    return bindings_for([schedule_id], db)[schedule_id]


def rules_left_behind(schedule: Schedule, db: sqlite3.Connection) -> list[str]:
    """The enabled rules that would still start this schedule once its script is registered again, by id.

    Reads only its owner's scope, by index: a rule starts only its writer's own script, and one whose
    writer has left its scope is held (``events.rules``). A rule CORSIA installed is left out: its
    installer keeps the rule and the schedule's id together.
    """
    owner = get_thread(schedule.thread_id, db=db)
    if owner is None:
        return []
    return sorted(row[0] for row in db.execute(
        "SELECT id FROM event_rules WHERE scope=? AND action='run_script' AND enabled=1 AND script_id=? "
        "AND origin NOT LIKE 'rule_set:%'", (scope_label(owner["project_id"]), schedule.id),
    ))


def rules_hash(bindings: list[tuple[str, str]]) -> str:
    """The hash of a schedule's rule list, as the panel loads it and the decision sends it back."""
    return hashlib.sha256(json.dumps([list(pair) for pair in bindings]).encode("utf-8")).hexdigest()


def rule_fingerprint(rule_id: str, db: sqlite3.Connection) -> str | None:
    """The rule's fingerprint now, read from its row at run start; None when the rule is gone."""
    row = db.execute(f"SELECT {_COLUMNS} FROM event_rules WHERE id=?", (rule_id,)).fetchone()
    return None if row is None else _fingerprint(row)
