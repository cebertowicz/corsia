"""The api-layer readers ``infra.audit_reads`` dispatches to, keyed by metric name.

``infra.audit_reads`` takes these readers from its caller rather than importing the api
layer. The HTTP route and the ``audit_read`` tool both pass this one mapping, so a new
reader-supplied metric is wired here once.
"""

from __future__ import annotations

from collections.abc import Callable

from api.audit_agent_hours import read_agent_hours
from api.audit_cache_gaps import read_cache_gaps
from api.audit_restart_holds import read_restart_holds
from api.audit_review_rounds import read_review_rounds
from api.audit_tool_results import read_tool_results
from api.audit_usage_by_kind import read_usage_by_kind

#: The hours metrics take (db, metric, user, project, since, until, limit); the rest take
#: (db, user, since, until, limit). ``infra.audit_reads`` calls each by that split.
#: restart_holds alone takes (db, user, project, since, until, limit): its scope is the
#: caller's user and project, like checkpoint_health. The route and the tool read it in
#: pieces through ``api.audit_restart_report``; the reader here is the same report in one go.
READERS: dict[str, Callable[..., list]] = {
    "agent_hours": read_agent_hours,
    "agent_day_levels": read_agent_hours,
    "usage_by_kind": read_usage_by_kind,
    "cache_gaps": read_cache_gaps,
    "review_rounds": read_review_rounds,
    "tool_results": read_tool_results,
    "restart_holds": read_restart_holds,
}
