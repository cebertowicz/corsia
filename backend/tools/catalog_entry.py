"""One tool catalog entry: the product metadata the catalog declares per tool."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

ToolStatus = Literal["active", "substrate", "admin", "suspect", "retired"]
ToolCategory = Literal[
    "filesystem",
    "edit",
    "shell",
    "web",
    "browser",
    "history",
    "memory",
    "projects",
    "coordination",
    "delegation",
    "plans",
    "automations",
    "documents",
    "artifacts",
    "connection_admin",
    "host_access",
    "processes",
    "discovery",
    "email",
    "messages",
    "google_workspace",
    "microsoft",
    "microsoft_mail",
    "microsoft_calendar",
    "microsoft_files",
]


@dataclass(frozen=True)
class ToolCatalogEntry:
    """Product metadata for one registry tool.

    ``authority`` is descriptive classification for audit/review surfaces. Tool
    enforcement remains in each tool's implementation or its backing service.
    A ``core`` tool is advertised with its full schema on every call; every
    other tool is listed by ``summary`` in its pack's line of the
    ``tools_load`` index and reached through ``tools_load``/``tool_call``.
    An ``account_bound`` tool is only counted in its pack's index line: it
    serves a connected account, so naming it costs everyone else tokens.
    The index is the same for every caller on purpose: a tool only one role
    may use is listed to all, and refuses any other caller itself.
    """

    category: ToolCategory
    status: ToolStatus = "active"
    external_harness: bool = True
    authority: str = "session"
    core: bool = False
    summary: str = ""
    account_bound: bool = False
    #: A durable external or hard-to-undo effect that proposes Serious triage.
    serious_effect: bool = False
    # The row verb a call of this tool reads as, e.g. "Reading" in "Reading a.md".
    activity: str = field(kw_only=True)
