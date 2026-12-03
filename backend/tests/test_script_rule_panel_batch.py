"""Rule labels are resolved in batches without changing what the panel reads."""
import json
import sqlite3

from automation.script_rule_binding import panel_rules
from events.connectors.measurement import AGENT_SCOPE_PREFIX


def _panel(count):
    db = sqlite3.connect(":memory:")
    db.executescript('''
        CREATE TABLE threads (id TEXT PRIMARY KEY, title TEXT);
        CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT);
        CREATE TABLE event_rules (id TEXT, kind TEXT, scope TEXT, connector TEXT, event_type TEXT,
          "match" TEXT, action TEXT, "to" TEXT, created_by TEXT, script_id TEXT, enabled INTEGER);
        INSERT INTO threads VALUES ('writer', 'Writer'), ('agent', 'Agent');
        INSERT INTO projects VALUES ('project', 'Project');
    ''')
    tests = [{"field": "scope", "op": "in", "value": ["workspace", "project", AGENT_SCOPE_PREFIX + "agent", "missing"]}]
    for i in range(count):
        db.execute('INSERT INTO event_rules VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                   (f'rule-{i:03}', 'event', 'workspace', 'measurement', 'measurement.movement_digest',
                    json.dumps(tests), 'run_script', 'writer', 'writer', 'script', 1))
    statements = []
    db.set_trace_callback(statements.append)
    result = panel_rules(['script'], db)['script']
    db.close()
    return result, [s for s in statements if s.lstrip().upper().startswith('SELECT')]


def test_panel_query_count_does_not_grow_with_rule_count():
    _, one = _panel(1)
    _, fifty = _panel(50)
    assert len(one) == len(fifty) == 3


def test_panel_labels_match_existing_output():
    result, _ = _panel(1)
    shown = result[0][1]
    assert json.dumps(shown, ensure_ascii=False, separators=(',', ':')) == json.dumps({
        'connector': 'measurement', 'event_type': 'measurement.movement_digest',
        'match': [{'field': 'scope', 'op': 'in', 'value': ['workspace', 'project', AGENT_SCOPE_PREFIX + 'agent', 'missing']}],
        'written_by': 'Writer', 'source_label': 'Measurement', 'event_label': 'a measure moves outside its normal range',
        'field_labels': {'scope': 'the scope it measures'}, 'field_phrases': {},
        'value_labels': {'scope': {'workspace': 'the workspace', 'project': 'the project “Project”',
                                   AGENT_SCOPE_PREFIX + 'agent': 'the agent “Agent”'}},
    }, ensure_ascii=False, separators=(',', ':'))
