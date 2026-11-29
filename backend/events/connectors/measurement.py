"""Measurement connector manifest for movement and learning reports.

Both platform-produced report types are informational unless their declared
wake fact promotes them. The payloads carry no type of their own: each delivery
function names its event type explicitly, and ``_classify`` answers only for a
payload normalized without one, which is a movement digest. Payload contracts and their strict validators live beside their
delivery functions (``events/movement_report.py``, ``events/learning_report.py``).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from events.connectors import ConnectorManifest, EventTypeDecl, register

MEASUREMENT_CONNECTOR = "measurement"
MEASUREMENT_INTEGRATION = "measurement"
MOVEMENT_REPORT_TYPE = "movement-report"
MOVEMENT_DIGEST_EVENT = "measurement.movement_digest"
LEARNING_REPORT_TYPE = "learning-report"
LEARNING_REPORT_EVENT = "measurement.learning_report"
_FILTERABLE = ("scope",)
#: A report's scope is ``workspace``, a project id, or this prefix and an agent's thread id.
AGENT_SCOPE_PREFIX = "agent:"
# The validators admit exact key sets, so a payload carries only its own type's facts.
_FACT_KEYS = ("scope", "report_date", "report_key", "breach", "moves", "wake", "items")


def _classify(raw: dict[str, Any]) -> str:
    return MOVEMENT_DIGEST_EVENT


def _extract_facts(raw: dict[str, Any], _resolved: Any = None) -> dict[str, Any]:
    return {k: raw[k] for k in _FACT_KEYS if raw.get(k) is not None}


def _artifact_ref(event_type: str, facts: dict, raw: dict) -> dict | None:
    key = facts.get("report_key")
    if key is None:
        return None
    artifact_type = {
        MOVEMENT_DIGEST_EVENT: MOVEMENT_REPORT_TYPE,
        LEARNING_REPORT_EVENT: LEARNING_REPORT_TYPE,
    }[event_type]
    return {"integration": MEASUREMENT_INTEGRATION, "type": artifact_type,
            "external_id": key}


def _scope_labels(values: Mapping[str, list[Any]], db: Any) -> dict[str, dict[str, str]]:
    """Name all tested scopes with at most one read per table."""
    scopes = values.get("scope", [])
    labels = {"workspace": "the workspace"} if "workspace" in scopes else {}
    if db is not None:
        agents = {v[len(AGENT_SCOPE_PREFIX):] for v in scopes if isinstance(v, str) and v.startswith(AGENT_SCOPE_PREFIX)}
        projects = {v for v in scopes if isinstance(v, str) and v != "workspace" and not v.startswith(AGENT_SCOPE_PREFIX)}
        if agents:
            rows = db.execute(f"SELECT id, title FROM threads WHERE id IN ({','.join('?' * len(agents))})", tuple(agents))
            labels.update({AGENT_SCOPE_PREFIX + row[0]: f"the agent “{row[1]}”" for row in rows if row[1]})
        if projects:
            rows = db.execute(f"SELECT id, name FROM projects WHERE id IN ({','.join('?' * len(projects))})", tuple(projects))
            labels.update({row[0]: f"the project “{row[1]}”" for row in rows if row[1]})
    return {"scope": labels} if labels else {}


MANIFEST = register(ConnectorManifest(
    connector=MEASUREMENT_CONNECTOR,
    namespace=MEASUREMENT_CONNECTOR,
    version="1",
    event_types={
        MOVEMENT_DIGEST_EVENT: EventTypeDecl(
            MOVEMENT_DIGEST_EVENT, ("report_key",), _FILTERABLE,
            artifact_type=MOVEMENT_REPORT_TYPE,
            artifact_integration=MEASUREMENT_INTEGRATION,
            event_class="informational",
            actionable_when={"breach": True},
            collapse_fact="report_key",
            digest_line_facts=("scope", "report_date", "report_key", "breach", "moves")),
        LEARNING_REPORT_EVENT: EventTypeDecl(
            LEARNING_REPORT_EVENT, ("report_key",), _FILTERABLE,
            artifact_type=LEARNING_REPORT_TYPE,
            artifact_integration=MEASUREMENT_INTEGRATION,
            event_class="informational",
            actionable_when={"wake": True},
            collapse_fact="report_key",
            digest_line_facts=("scope", "report_date", "report_key", "items")),
    },
    classify=_classify,
    extract_facts=_extract_facts,
    build_artifact_ref=_artifact_ref,
    label="Measurement",
    event_labels={MOVEMENT_DIGEST_EVENT: "a measure moves outside its normal range",
                  LEARNING_REPORT_EVENT: "a learning report is ready"},
    fact_labels={"scope": "the scope it measures"},
    value_labels=_scope_labels,
))
