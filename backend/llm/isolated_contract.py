"""Request and telemetry contracts for isolated structured inference."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Awaitable, Callable, Literal

from infra.cache_write_split import cache_write_split_from
from infra.provider_usage import from_codex, unmeasured_ledger_row
from llm.isolated_failure import nonnegative_cost, nonnegative_count
from llm.resolution import ExecutionTarget


DEFAULT_ISOLATED_TIMEOUT_SECONDS = 300.0
StructuredDispatchObserver = Callable[[], Awaitable[None]]
StructuredRawResultObserver = Callable[
    [dict[str, Any], dict[str, Any] | None],
    Awaitable[None],
]


@dataclass(slots=True)
class IsolatedStructuredUsageCollector:
    """Checkpoint usage records captured outside the request payload."""

    usage_records: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class IsolatedStructuredTelemetry:
    """Bounded provider-neutral observations from one detached invocation."""

    catalog_id: str
    harness: str
    transport_model: str
    reported_model: str | None
    prompt_tokens: int | None
    completion_tokens: int | None
    cache_creation_tokens: int | None
    cache_read_tokens: int | None
    total_tokens: int | None
    cost_usd: float | None
    cost_source: Literal["provider_reported", "corsia_pricing"] | None
    elapsed_ms: int
    usage_available: bool
    #: The model the catalog target expects to run as, the ledger's fallback identity.
    expected_reported_model: str | None = None
    #: The vendor's own 5-minute / 1-hour cache-write breakdown, or None when
    #: the vendor reported none. A breakdown of ``cache_creation_tokens``,
    #: never added to any total; only the Claude paths report it.
    cache_write_split: tuple[int, int] | None = None


TelemetrySink = Callable[[IsolatedStructuredTelemetry], object]

_USAGE_FIELDS = ("prompt_tokens", "completion_tokens", "cache_creation_tokens",
                 "cache_read_tokens", "total_tokens", "cost_usd")


def recorded_usage(telemetry: IsolatedStructuredTelemetry) -> dict[str, int | float | None]:
    """A detached call's tokens in the disjoint ledger contract; Codex's cached subset converts once, in its owner."""
    if telemetry.harness != "codex":
        usage = {name: getattr(telemetry, name) for name in _USAGE_FIELDS}
        # The split keys appear only when the vendor reported both counts; a
        # call without one renders exactly the keys it renders today.
        if telemetry.cache_write_split is not None:
            usage["cache_creation_5m_tokens"] = telemetry.cache_write_split[0]
            usage["cache_creation_1h_tokens"] = telemetry.cache_write_split[1]
        return usage
    # Capture already applied Codex's default of 0 to an omitted write count,
    # so None here is a count that was reported but unusable: unknown.
    codex_usage = from_codex({
        "inputTokens": telemetry.prompt_tokens,
        "cachedInputTokens": telemetry.cache_read_tokens,
        "cacheWriteInputTokens": telemetry.cache_creation_tokens,
        "outputTokens": telemetry.completion_tokens,
    })
    return dict(codex_usage.ledger_row() if codex_usage is not None else unmeasured_ledger_row())


def normalize_subscription_telemetry(
    telemetry: IsolatedStructuredTelemetry,
) -> IsolatedStructuredTelemetry:
    """Remove non-charge dollars from subscription-harness telemetry."""
    from llm.pricing import is_subscription_usage

    if is_subscription_usage(telemetry.harness):
        return replace(telemetry, cost_usd=None, cost_source=None)
    return telemetry


@dataclass(slots=True)
class _TelemetryAccumulator:
    """Invocation-local observations; never retains provider payloads."""

    reported_model: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cache_creation_tokens: int | None = None
    cache_read_tokens: int | None = None
    total_tokens: int | None = None
    cost_usd: float | None = None
    cost_source: Literal["provider_reported", "corsia_pricing"] | None = None
    cache_write_split: tuple[int, int] | None = None

    def snapshot(
        self,
        target: ExecutionTarget,
        *,
        elapsed_ms: int,
    ) -> IsolatedStructuredTelemetry:
        token_usage = (
            self.prompt_tokens,
            self.completion_tokens,
            self.cache_creation_tokens,
            self.cache_read_tokens,
            self.total_tokens,
        )
        telemetry = IsolatedStructuredTelemetry(
            catalog_id=target.catalog_id,
            harness=target.harness,
            transport_model=target.transport_model,
            reported_model=self.reported_model,
            prompt_tokens=self.prompt_tokens,
            completion_tokens=self.completion_tokens,
            cache_creation_tokens=self.cache_creation_tokens,
            cache_read_tokens=self.cache_read_tokens,
            total_tokens=self.total_tokens,
            cost_usd=self.cost_usd,
            cost_source=self.cost_source,
            elapsed_ms=elapsed_ms,
            usage_available=any(value is not None for value in token_usage),
            expected_reported_model=target.expected_reported_model,
            cache_write_split=self.cache_write_split,
        )
        return normalize_subscription_telemetry(telemetry)


def _capture_claude_telemetry(
    envelope: dict[str, Any],
    target: ExecutionTarget,
    request: "IsolatedStructuredRequest",
) -> None:
    observed = request._telemetry
    model_usage = envelope.get("modelUsage")
    if isinstance(model_usage, dict):
        expected = target.expected_reported_model or target.transport_model
        if isinstance(model_usage.get(expected), dict):
            observed.reported_model = expected
        elif len(model_usage) == 1:
            sole_model, metadata = next(iter(model_usage.items()))
            if isinstance(sole_model, str) and isinstance(metadata, dict):
                observed.reported_model = sole_model

    usage = envelope.get("usage")
    if isinstance(usage, dict):
        token_fields = {
            "input_tokens": "prompt_tokens",
            "output_tokens": "completion_tokens",
            "cache_creation_input_tokens": "cache_creation_tokens",
            "cache_read_input_tokens": "cache_read_tokens",
            "total_tokens": "total_tokens",
        }
        for source, destination in token_fields.items():
            if source in usage:
                setattr(observed, destination, nonnegative_count(usage[source]))
        # The vendor's own 5m/1h cache-write breakdown, when it reported both.
        observed.cache_write_split = cache_write_split_from(usage)
    cost = nonnegative_cost(envelope.get("total_cost_usd"))
    if cost is not None:
        observed.cost_usd = cost
        observed.cost_source = "provider_reported"


@dataclass(frozen=True, slots=True)
class IsolatedStructuredRequest:
    """Caller-owned policy and result contract for one detached invocation."""

    system_prompt: str
    user_prompt: str
    output_schema: dict[str, Any]
    max_output_tokens: int
    # The same source conversation in provider-native message form. Transports
    # that accept a message array send this; single-prompt harnesses send the
    # equivalent flattened ``user_prompt``. Empty for ordinary single-turn use.
    source_messages: tuple[dict[str, str], ...] = ()
    thread_id: str | None = None
    actor_thread_id: str | None = None
    vendor_account_id: str | None = None
    vendor_account_bound: bool = False
    vendor_account_receipt: object | None = None
    vendor_launch: object | None = None
    reasoning_effort: str | None = None
    timeout_seconds: float | None = DEFAULT_ISOLATED_TIMEOUT_SECONDS  # caller-owned if None
    allow_provider_retries: bool = False
    require_reported_model: bool = True
    require_raw_terminal: bool = True
    require_structured_output: bool = True
    # Whether a reply stopped by ``max_output_tokens`` still counts as a
    # result. Off by default: a reviewer verdict or a host-access ruling cut
    # off mid-sentence is not an answer. Callers whose ceiling exists only to
    # stop a runaway — checkpoints, whose paid call is a whole pass over the
    # thread's history — turn it on and salvage what they bought.
    accept_truncated_output: bool = False
    dispatch_observer: StructuredDispatchObserver | None = field(
        default=None,
        compare=False,
        repr=False,
    )
    raw_result_observer: StructuredRawResultObserver | None = field(
        default=None,
        compare=False,
        repr=False,
    )
    telemetry: IsolatedStructuredUsageCollector | None = field(
        default=None,
        compare=False,
        repr=False,
    )
    _telemetry: _TelemetryAccumulator = field(
        default_factory=_TelemetryAccumulator,
        repr=False,
        compare=False,
    )


def prepare_isolated_structured_request(
    *,
    system_prompt: str,
    user_prompt: str,
    output_schema: dict[str, Any],
    max_output_tokens: int,
    reasoning_effort: str | None,
    timeout_seconds: float,
    thread_id: str | None,
    actor_thread_id: str | None,
    account_id: str | None,
    account_bound: bool,
) -> tuple[IsolatedStructuredRequest, _TelemetryAccumulator]:
    """Validate caller input and create one request with its telemetry owner."""
    from llm.isolated_admission import validate_request

    telemetry = _TelemetryAccumulator()
    request = IsolatedStructuredRequest(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        output_schema=validate_request(
            system_prompt,
            user_prompt,
            output_schema,
            max_output_tokens,
            timeout_seconds,
        ),
        max_output_tokens=max_output_tokens,
        reasoning_effort=reasoning_effort,
        timeout_seconds=float(timeout_seconds),
        thread_id=thread_id,
        actor_thread_id=actor_thread_id,
        vendor_account_id=account_id,
        vendor_account_bound=account_bound,
        _telemetry=telemetry,
    )
    return request, telemetry
