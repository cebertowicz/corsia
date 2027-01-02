"""Connector manifests — the declared-data home for source-specific facts.

A connector contributes CORSIA routability as **data, not code** (PS32): each
manifest declares its event types, the facts they carry, the identity formula,
relationships, artifact identity, artifact extractors and shipped observe rules. The
generic event and result-observer paths read these manifests; they never branch
on a connector name. This is the only place connector tokens may
appear (enforced by ``tests/coordination_mvp/test_guards.py``).

Adding a new integration = register a new manifest here. No release.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from events.connector_workflows import ShippedWorkflowDecl
from events.connectors.receiver import ReceiverDecl
from events.identity_formula import RelationshipDecl


@dataclass(frozen=True)
class EventTypeDecl:
    """A normalized (product/domain) event type a connector can emit."""

    event_type: str                                   # e.g. "pr.opened"
    identity_facts: tuple[str, ...]                    # IdentityFormula input keys
    filterable_fields: tuple[str, ...]                 # facts user/agent rules may bind
    artifact_type: str | None = None                   # registry type for artifact_ref
    artifact_integration: str | None = None            # registry integration
    relationships: tuple[RelationshipDecl, ...] = ()
    event_class: str = "informational"                 # actionable | informational
    ownerless_ok: bool = False
    # Declared fact rule (every field must equal) that promotes one event of an
    # informational type to actionable. A producer never sets the class; a
    # missing fact fails closed to ``event_class``.
    actionable_when: Mapping[str, Any] | None = None
    # Fact whose value groups this type's digest notes (one note per value).
    collapse_fact: str | None = None
    # Facts a digest note's line shows the agent, in this order. Never a fact
    # carrying outside text (a subject, a sender): undeclared facts stay out.
    digest_line_facts: tuple[str, ...] = ()
    # The name the platform's own router gives this event (a webhook's internal
    # event), when one routes it; agent-written rules on that path read this type.
    routed_event: str | None = None
    # "none": rule 0 adds no owner target; only the declaring rule set's rules deliver it.
    default_delivery: str = "owner"


@dataclass(frozen=True)
class ObservedArtifactDecl:
    """Canonical artifact identity extracted from a confirmed command result."""

    integration: str
    type: str
    external_id: str
    title: str | None = None
    path: str | None = None
    metadata: Mapping[str, Any] | None = None
    created_event_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ShippedObserveRuleDecl:
    """An observe rule shipped with this connector's manifest."""

    id: str
    tool: str
    argv_prefix: tuple[str, ...]
    item_type: str


@dataclass(frozen=True)
class ConnectorManifest:
    """All declared data + resolvers for one source connector / internal domain."""

    connector: str                                     # "github" | "gmail" | "document" | "plan"
    namespace: str                                     # source namespace (EM35)
    version: str
    event_types: Mapping[str, EventTypeDecl]
    classify: Callable[[dict], str]                    # raw payload -> event_type
    # raw payload + what routing already resolved for it (or None) -> flat facts
    extract_facts: Callable[[dict, Mapping[str, Any] | None], dict]
    build_artifact_ref: Callable[[str, dict, dict], dict | None]
    # One extractor per artifact type a tool result can name: it takes the artifact's identity
    # from the command output, never from text the artifact carries. An ``observe`` rule names
    # one by its artifact type (``item_type``).
    artifact_extractors: Mapping[str, Callable[[str], ObservedArtifactDecl | None]] = field(
        default_factory=dict)
    shipped_observe_rules: tuple[ShippedObserveRuleDecl, ...] = ()
    shipped_workflows: Mapping[str, ShippedWorkflowDecl] = field(default_factory=dict)
    app_identities: frozenset[str] = frozenset()
    resolve_relationships: Callable[[str, dict, dict], tuple[dict, ...]] = (
        lambda event_type, facts, raw: ()
    )
    # The fact naming the repository an event comes from and the repositories a
    # project tracks (``None`` when they can't be read). With both, a rule's test on
    # that fact compares without case and must name one the writer's project tracks.
    # The fact is what a self-rule must name on an event routing gave no thread
    # (``rules.reaches_unrouted``; for another writer than the event's requester,
    # ``rules.reaches_unowned``).
    repository_fact: str | None = None
    project_repositories: Callable[[str], frozenset[str] | None] | None = None
    # Rule scopes whose writers' rules to themselves may fire on an event routing gave no thread.
    # None means the scopes could not be read; no resolver means such an event reaches no rule.
    unrouted_scope: Callable[[Mapping[str, Any]], frozenset[str] | None] | None = None
    # A CORSIA-produced (platform) event's fact naming the agent that asked for it: with no
    # artifact owner, the event still reaches that agent's own rules (``events.rules``).
    requester_fact: str | None = None
    # That event's fact naming the rule the request came from. Its scope is the one the
    # request was made in, which the requester may since have left (``rule_reads.started_in``).
    request_rule_fact: str | None = None
    # How a rule's eq, not_eq and in tests compare a fact, when not exactly: ``"caseless"``
    # ignores case; ``"domain"`` ignores case and also matches subdomains on a dot boundary
    # (``acme.com`` matches ``em.acme.com``, never ``notacme.com``). Read by ``events.rule_match``.
    fact_comparison: Mapping[str, str] = field(default_factory=dict)
    # How the connector receives webhooks under ``/webhooks/<connector>/``; ``None`` mounts none.
    receiver: ReceiverDecl | None = None
    # What a person reads for this source, its events and its facts where a rule is shown to them
    # (a script approval's rule list, ``readable``). Anything without one shows its own name.
    label: str | None = None
    event_labels: Mapping[str, str] = field(default_factory=dict)
    fact_labels: Mapping[str, str] = field(default_factory=dict)
    # A true/false fact read as a phrase for each value ("it’s a draft", "it isn’t a draft").
    fact_phrases: Mapping[str, tuple[str, str]] = field(default_factory=dict)
    # Resolve the source's tested values together; missing labels leave values as stored.
    value_labels: Callable[[Mapping[str, list[Any]], Any], Mapping[str, Mapping[str, str]]] | None = None

    def routed_type(self, routed_event: str) -> str | None:
        """The declared type the router's ``routed_event`` is, if one declares it."""
        return next((decl.event_type for decl in self.event_types.values()
                     if decl.routed_event == routed_event), None)

    def decl(self, event_type: str) -> EventTypeDecl:
        """Return a declared event type or reject loudly (EM7)."""
        try:
            return self.event_types[event_type]
        except KeyError as exc:
            raise UnregisteredEventTypeError(
                f"{self.connector}: event type {event_type!r} not declared "
                f"(have {sorted(self.event_types)})"
            ) from exc


class UnregisteredEventTypeError(KeyError):
    """An event type that no manifest declares — rejected before delivery (EM7)."""


class UnregisteredConnectorError(KeyError):
    """A source with no registered manifest — rejected loudly (EM11)."""


_REGISTRY: dict[str, ConnectorManifest] = {}


def register(manifest: ConnectorManifest) -> ConnectorManifest:
    """Register a connector manifest (idempotent by connector name)."""
    _REGISTRY[manifest.connector] = manifest
    return manifest


def get_manifest(connector: str) -> ConnectorManifest:
    """Return a registered manifest or reject loudly (EM11)."""
    try:
        return _REGISTRY[connector]
    except KeyError as exc:
        raise UnregisteredConnectorError(
            f"no manifest registered for connector {connector!r} "
            f"(have {sorted(_REGISTRY)})"
        ) from exc


def registered_connectors() -> tuple[str, ...]:
    """All registered connector names."""
    return tuple(sorted(_REGISTRY))


def readable(connector: str, event_type: str, facts: Iterable[str],
             values: Mapping[str, Iterable[Any]] | None = None, db: Any = None) -> dict[str, Any]:
    """A rule's source, event and tested facts as a person reads them; None or left out when undeclared.

    ``values`` are the values the rule tests each fact against; those the source names in words come back
    in ``value_labels``, keyed by the value as text.
    """
    return readable_many([(connector, event_type, facts, values or {})], db)[0]


def readable_many(rules: Iterable[tuple[str, str, Iterable[str], Mapping[str, Iterable[Any]]]],
                  db: Any = None) -> list[dict[str, Any]]:
    """Name all rules together, calling each source's value resolver once."""
    items = [(source, event, tuple(facts), {k: list(v) for k, v in values.items()})
             for source, event, facts, values in rules]
    grouped: dict[str, dict[str, list[Any]]] = {}
    for source, _, _, values in items:
        for fact, tested in values.items():
            grouped.setdefault(source, {}).setdefault(fact, []).extend(tested)
    labels = {source: manifest.value_labels(values, db)
              for source, values in grouped.items()
              if (manifest := _REGISTRY.get(source)) is not None and manifest.value_labels is not None}
    result: list[dict[str, Any]] = []
    for source, event, facts, values in items:
        manifest = _REGISTRY.get(source)
        if manifest is None:
            result.append({"source_label": None, "event_label": None, "field_labels": {}, "field_phrases": {}, "value_labels": {}})
            continue
        named = {}
        for fact, tested in values.items():
            available = labels.get(source, {}).get(fact, {})
            words = {str(value): available[str(value)] for value in tested if str(value) in available}
            if words:
                named[fact] = words
        result.append({"source_label": manifest.label, "event_label": manifest.event_labels.get(event),
                       "field_labels": {fact: manifest.fact_labels[fact] for fact in facts if fact in manifest.fact_labels},
                       "field_phrases": {fact: list(manifest.fact_phrases[fact]) for fact in facts if fact in manifest.fact_phrases},
                       "value_labels": named})
    return result


def artifact_extractor(
    connector: str, item_type: str,
) -> Callable[[str], ObservedArtifactDecl | None] | None:
    """The connector's extractor for one artifact type, or ``None`` when it declares none."""
    manifest = _REGISTRY.get(connector)
    return manifest.artifact_extractors.get(item_type) if manifest else None


def app_matches(stamp_app: str | None, connector: str) -> bool:
    """Whether a stamped app identity belongs to the connector."""
    manifest = _REGISTRY.get(connector)
    return bool(stamp_app and manifest and stamp_app in manifest.app_identities)


def extractor_connectors(item_type: str) -> tuple[str, ...]:
    """The connectors that declare an extractor for ``item_type``."""
    return tuple(connector for connector in sorted(_REGISTRY)
                 if item_type in _REGISTRY[connector].artifact_extractors)


def _load_builtin_manifests() -> None:
    """Import the built-in connector modules so they self-register."""
    from events.connectors import (  # noqa: F401
        document,
        github,
        gmail,
        library,
        mailhost,
        measurement,
        microsoft,
        plan,
        worker,
    )


_load_builtin_manifests()
