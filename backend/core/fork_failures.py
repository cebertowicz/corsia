"""Typed launch, authentication and usage-limit failures shared by disposable fork adapters."""

from core.fork_types import ProviderForkRejected


class ForkBinaryResolutionError(ProviderForkRejected, ValueError):
    """The selected harness executable could not be resolved or launched."""


class ForkCredentialsUnavailable(ProviderForkRejected):
    """A typed provider or launch result proves credentials are unavailable."""


class ForkUsageLimit(ProviderForkRejected):
    """A fork stopped at an account usage limit: the work on its page waits rather than retrying."""


def provider_failure(harness: str, detail: str, cause: str | None = None) -> None:
    """A provider error never counts as a clean end; an account usage limit is named as one."""
    from llm.error_cause import harness_cause_kind

    if harness_cause_kind(harness, cause, detail) == "usage_limit":
        raise ForkUsageLimit(detail)
    raise ProviderForkRejected(detail)


def at_usage_limit(error: BaseException | None) -> bool:
    """The fork stopped at an account usage limit: named so by its provider, or refused at admission because
    the account is usage-limited. Any other admission refusal (signed out, say) is an ordinary failure."""
    from connections.account_policy import AccountAdmissionError
    from llm.model_status import USAGE_LIMITED

    return isinstance(error, ForkUsageLimit) or (
        isinstance(error, AccountAdmissionError) and error.reason == USAGE_LIMITED)
