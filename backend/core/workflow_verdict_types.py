"""The records a verdict is made of: definitions, run histories, the frozen plan, arms, the verdict itself.

Split out of ``core.workflow_verdict_rules`` (which imports and re-exposes them) to keep that file inside the
size standard; the rules read these, nothing here decides.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, replace
from typing import Mapping

from loguru import logger

from core.workflow_verdicts import DEFAULT_CONFIDENCE, POLICY_VERSION, MeasureCall, PlannedMeasure, Run, parse_ts

PLAN_TEXT_LIMIT = 2_000  # infra.outcome_event_attributes: measurement.verdict.planned plan


class PlanTooLong(ValueError):
    """A frozen plan that does not fit the record even without its MDC and its skipped versions."""


def subject_of(kind: str, name: str, version: str) -> str:
    """A verdict's subject key, ``<kind>:<name>@<version>`` (workflow or lesson).

    The open-set SQL builds the same key to skip reached subjects (``workflow_verdict_read._OPEN_WORKFLOWS_SQL``,
    ``lesson_trial_verdicts.OPEN_TRIALS_SQL``); change all three together.
    """
    return f"{kind}:{name}@{version}"


def split_subject(subject: str) -> tuple[str, str, str]:
    """``subject_of`` reversed: kind, name, version. A version is a hash, so the last '@' splits it off."""
    kind, _, rest = subject.partition(":")
    name, _, version = rest.rpartition("@")
    return kind, name, version


@dataclass(frozen=True)
class Definition:
    kind: str
    name: str
    version: int
    spec: Mapping[str, object]
    synced_at: str
    removed: bool
    file_path: str
    version_attr: str | None = None


@dataclass(frozen=True)
class WorkflowHistory:
    ref: str
    owner: str | None
    runs: tuple[Run, ...]
    definitions: tuple[Definition, ...] = ()
    # Event-derived verdict runs use this rule in verdict slice 5.
    version_attr: str | None = None
    verdict_confidence: float = DEFAULT_CONFIDENCE
    verdict_confidence_reason: str | None = None
    excluded: Mapping[str, int] = field(default_factory=dict)  # never-judged runs, counted: unversioned, local_edit

    def _in_start_order(self) -> list[Run]:
        return sorted(self.runs, key=lambda item: (parse_ts(item.started_at), item.run_id))

    def versions(self) -> list[str]:
        """Judged versions by first use (v1, v2, ...)."""
        first: dict[str, str] = {}
        for run in self._in_start_order():
            first.setdefault(run.version, run.started_at)
        return list(first)

    def first_use(self, version: str) -> str:
        return min((run.started_at for run in self.runs if run.version == version), key=parse_ts)

    def successor(self, version: str) -> tuple[str, str] | None:
        """The version that replaced ``version`` and when: the first other version to run after its last run,
        whether newer or rolled back to; None while it is still the one in use."""
        ordered = self._in_start_order()
        last = max(i for i, run in enumerate(ordered) if run.version == version)
        after = next((run for run in ordered[last + 1:] if run.version != version), None)
        return (after.version, after.started_at) if after is not None else None

    def predecessors(self, version: str) -> list[str]:
        """The other versions that ran before ``version``'s first use, latest run first: the one it replaced,
        then the one before that. The reverse of ``successor``: after v1, v2, back to v1, then v3, v3 replaced
        v1, so v1 comes before v2."""
        ordered = self._in_start_order()
        first = next(i for i, run in enumerate(ordered) if run.version == version)
        return list(dict.fromkeys(run.version for run in reversed(ordered[:first])))


@dataclass(frozen=True)
class FrozenPlan:
    subject: str
    version: str
    baseline: str | None
    skipped: tuple[str, ...]
    measures: tuple[PlannedMeasure, ...]
    minimum: int
    refusals: tuple[tuple[str, str], ...]
    seed: int
    policy_version: str = POLICY_VERSION
    confidence: float = DEFAULT_CONFIDENCE
    confidence_reason: str | None = None
    # Shown, never read by a rule: per deciding measure, its minimum detectable change at looks 1, 2 and 3.
    mdc: Mapping[str, tuple[float | None, ...]] = field(default_factory=dict)
    # Shown, never read by a rule: how many earlier skipped versions the record could not list after ``skipped``.
    skipped_more: int = 0

    def encoded(self) -> str:
        """The plan as the ``measurement.verdict.planned`` text; refusals keep only the KPI names.

        Only the writer calls this, as it stores the plan, so a trimmed plan is logged here and only here.
        """
        plan = self.fitted()
        if plan is not self:
            dropped = plan.skipped_more - self.skipped_more
            logger.warning("verdict_plan: {} stored without its MDC{}: {} characters with it; the record holds {}",
                           self.subject, f" and {plan.skipped_more} oldest skipped versions" if dropped else "",
                           len(self._text()), PLAN_TEXT_LIMIT)
        return plan._text()

    def fitted(self) -> FrozenPlan:
        """The plan as its record holds it: this plan itself when it fits.

        A plan too long for the record gives way only in what no rule reads: first its MDC (``decoded`` reads it
        back as none), then its oldest skipped versions, counted in ``skipped_more``, so a long revision history
        alone never stops a version being judged. One still too long without either raises :class:`PlanTooLong`,
        and the writer skips that subject alone. A new plan is decided on in this form, so its reached verdict's
        inputs match the plan its record keeps. Pure: :meth:`encoded` logs a trimmed plan when it is stored.
        """
        if len(self._text()) <= PLAN_TEXT_LIMIT:
            return self
        listed = list(self.skipped)
        while True:
            plan = replace(self, mdc={}, skipped=tuple(listed),
                           skipped_more=self.skipped_more + len(self.skipped) - len(listed))
            text = plan._text()
            if len(text) <= PLAN_TEXT_LIMIT:
                break
            if not listed:
                raise PlanTooLong(f"frozen plan for {self.subject} is {len(text)} characters without its MDC "
                                  f"and skipped versions; the record holds {PLAN_TEXT_LIMIT}")
            listed.pop()
        return plan

    def _text(self) -> str:
        """Empty ``mdc`` and zero ``skipped_more`` are left out, so a fitted plan encodes to the same text again."""
        data = {**asdict(self), "measures": [list(asdict(m).values()) for m in self.measures],
                "refusals": [name for name, _why in self.refusals]}
        for key in ("mdc", "skipped_more"):
            if not data[key]:
                data.pop(key)
        return json.dumps(data, sort_keys=True, separators=(",", ":"))

    @classmethod
    def decoded(cls, text: str) -> FrozenPlan:
        data = json.loads(text)
        return cls(data["subject"], data["version"], data["baseline"], tuple(data["skipped"]),
                   tuple(PlannedMeasure(*item) for item in data["measures"]), int(data["minimum"]),
                   tuple((name, "") for name in data["refusals"]), int(data["seed"]), data["policy_version"],
                   float(data.get("confidence", DEFAULT_CONFIDENCE)), data.get("confidence_reason"),
                   {name: tuple(values) for name, values in data.get("mdc", {}).items()},
                   int(data.get("skipped_more", 0)))


@dataclass(frozen=True)
class Verdict:
    word: str  # keep, revert (stored); changed_early, collecting, not_enough_data (computed on read)
    reason: str
    look: int
    calls: tuple[MeasureCall, ...] = ()
    inputs: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class Evaluation:
    subject: str
    owner: str | None
    plan: FrozenPlan
    verdict: Verdict
    plan_is_new: bool


@dataclass(frozen=True)
class TwoArms:
    """A neutral comparison input: the current/control arm and the changed arm."""

    control: tuple[Run, ...]
    changed: tuple[Run, ...]
    # Mental model, "Measured zero versus too few to tell": an unclear look 2 continues once, unless another
    # lesson waits for the same section. No reader of waiting lessons exists yet, so callers pass True.
    continue_if_unclear: bool = True
    # A fixed baseline (a workflow's previous version) or halves that grow together (a lesson's with and without).
    matched: bool = False


@dataclass(frozen=True)
class Snapshot:
    now: str
    workflows: tuple[WorkflowHistory, ...]
    plans: Mapping[str, FrozenPlan] = field(default_factory=dict)
    reached: frozenset[str] = frozenset()
    subjects: frozenset[str] | None = None  # None: all versions; set: this bounded open batch
