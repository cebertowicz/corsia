"""The agent-facing control of the agents' own GitHub account: status, connect, check, sign out.

Removing the account is the person's alone: it returns agent shells to the
person's own GitHub identity, so no action here removes it.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from infra.db_async import run_in_db, run_off_db
from infra.tool_result_errors import ToolResultText
from tools.base import Tool

ACTIONS = ("status", "install", "connect", "check", "sign_out")
_PROMPT_SECONDS = 15.0
_ACCOUNT_NAME = "Agents"
_PROMPT_NEXT = "retry connect; if it repeats, update GitHub CLI or report its prompt format"
_LOGIN_FAILURE_NEXT = "retry connect; if it exits again, check the GitHub CLI installation"
# The causes that prove a signed-in account's login can't work; only these discard it.
_DEAD_SIGNIN = frozenset({"credential_missing", "token_not_in_home", "token_rejected", "person_account"})
_REPLACE_SIGNIN_NEXT = "sign_out, then connect as the agents' account"
# For any other cause the account may be good, so its sign-in is kept.
_KEEP_SIGNIN_NEXT = {
    "verifying": "check, which waits for GitHub's answer; the account may be fine, so keep its sign-in",
    "verify_failed": "check again in a minute: GitHub gave no answer; the account may be fine, so keep its sign-in",
    "own_login_unknown": (
        "ask the person to sign in to GitHub on this computer with their own account, so CORSIA can tell it "
        "from the agents' account; then check"
    ),
    "github_executable_missing": "install, then check; the account may be fine, so keep its sign-in",
}
_OWN_CLI = "ask the person to install GitHub CLI on this computer"
_CHECK_NEXT = "check, which reads the account again; it may be fine, so keep its sign-in"


def _cli_is_pinned() -> bool:
    """Whether CORSIA has a GitHub CLI for this computer; without one, only a copy the person installs can work."""
    from tools.managed_runtime import pinned_executable_path

    return pinned_executable_path("gh") is not None


def _signed_in_next(cause: str | None) -> str:
    """The step for a signed-in account that isn't ready.

    A sign-in can land after the cause was read, so ``signed_out`` keeps it too.
    """
    if cause in _DEAD_SIGNIN:
        return _REPLACE_SIGNIN_NEXT
    if cause == "github_executable_missing" and not _cli_is_pinned():
        return f"{_OWN_CLI}, then check; the account may be fine, so keep its sign-in"
    return _KEEP_SIGNIN_NEXT.get(cause or "", _CHECK_NEXT)


def _signin_with_next(signin: dict[str, Any]) -> dict[str, Any]:
    """Add the recovery action for a named sign-in failure without vendor output."""
    cause = signin.get("cause")
    if cause == "prompt_unrecognized":
        return signin | {"next": _PROMPT_NEXT}
    if cause == "vendor_login_failed":
        return signin | {"next": _LOGIN_FAILURE_NEXT}
    if cause == "github_executable_missing" and not _cli_is_pinned():
        # No sign-in started, so there is none to check.
        return signin | {"next": f"{_OWN_CLI}, then connect"}
    return signin


def _failed(action: str, result: dict[str, Any]) -> bool:
    """Whether the action did not do its job; status, check and sign_out report state and never fail here.

    A connect did its job, as its description promises, only when the account is ready, the sign-in finished
    (``completed``), or the sign-in waits with a ``user_code`` for the person to enter. Every other answer is
    failed: a sign-in waiting with no code, any other status, or no sign-in at all (several rows, or a row
    already signed in), when the account's state is not ready.
    """
    if action == "install":
        return result.get("state") == "failed"
    if action != "connect":
        return False
    if "signin" not in result:
        return result.get("state") != "ready"
    signin = result["signin"]
    return not (signin.get("status") == "completed" or (signin.get("status") == "waiting" and signin.get("user_code")))


def _account_row(account_id: str | None) -> dict | None:
    from connections.vendor_accounts import get_account

    return get_account(account_id) if account_id is not None else None


async def _status(*, verify: bool = False, announce: bool = False) -> dict[str, Any]:
    """The account's state; ``announce`` adds the step that names an unchecked login to the person."""
    from connections import github_agent

    account = await (run_off_db(github_agent.verify_now) if verify else run_in_db(github_agent.view))
    shown = github_agent.source_state(account) | {"account_id": account.account_id}
    if announce and account.ready and account.unconfirmed:
        # Nothing on this computer shows the person's own login, so only they can tell it isn't theirs.
        shown["next"] = (
            f"tell the person: \"Your agents now act on GitHub as @{account.login}. If that's your own "
            "GitHub account, tell me and I'll sign it out.\" If they say it is theirs, call sign_out"
        )
    return shown


async def _install() -> dict[str, Any]:
    """Install only CORSIA's pinned GitHub CLI, never a user-wide copy."""
    from tools.managed_runtime import ManagedRuntimeError, ensure_runtime

    try:
        binary = await asyncio.to_thread(ensure_runtime, "gh")
    except ManagedRuntimeError as error:
        failed = {"state": "failed", "reason": str(error)}
        return failed if _cli_is_pinned() else failed | {"next": f"{_OWN_CLI}, then check"}
    return {
        "state": "installed",
        "binary": str(binary.with_name("gh")),
        "notice": "CORSIA installed GitHub CLI from GitHub; only CORSIA's agents use this copy.",
    }


async def _connect() -> dict[str, Any]:
    from connections import account_controls, github_agent
    from connections.vendor_accounts import add_account

    account = await run_in_db(github_agent.view)
    if account.state == "ready":
        return await _status(announce=True)
    if account.cause == "multiple_accounts":
        return await _status()
    account_id = account.account_id
    if account_id is None:
        account_id = (await run_in_db(add_account, github_agent.PROVIDER, _ACCOUNT_NAME))["id"]
    row = await run_in_db(_account_row, account_id)
    if row["state"] == "signed_in":
        # The step comes from the same read as the cause shown beside it.
        return github_agent.source_state(account) | {
            "account_id": account_id, "next": _signed_in_next(account.cause)}
    started = await account_controls.start_signin(account_id)
    if started.get("status") == "waiting":
        started = await account_controls.wait_for_prompt(account_id, timeout=_PROMPT_SECONDS)
    return {"signin": _signin_with_next(started)}


async def _check() -> dict[str, Any]:
    from connections import account_controls, github_agent
    from connections.vendor_accounts import AccountError

    account = await run_in_db(github_agent.view)
    shown: dict[str, Any] = {}
    if account.account_id is not None:
        try:
            shown["signin"] = _signin_with_next(await account_controls.check_signin(account.account_id))
        except AccountError:
            pass  # no sign-in in this process: the account's own state answers
    account_state = await _status(verify=True, announce=True)
    # A step the account needs is read at the top, like a sign-in's.
    step = {"next": account_state.pop("next")} if "next" in account_state else {}
    return shown | {"account": account_state} | step


async def _sign_out() -> dict[str, Any]:
    from connections import account_controls, github_agent

    account = await run_in_db(github_agent.view)
    if account.account_id is None:
        return await _status()
    row = await run_in_db(_account_row, account.account_id)
    if row["state"] != "signed_in":
        return await _status()
    _, cleanup = await account_controls.sign_out(account.account_id, expected_revision=row["revision"])
    return {"account": await _status(), "cleanup": {"status": cleanup["status"], "cause": cleanup["cause"]}}


class GitHubAgentAccountTool(Tool):
    """Read and drive the agents' own GitHub account through the product's sign-in."""

    @property
    def name(self) -> str:
        return "github_agent_account"

    @property
    def description(self) -> str:
        return (
            "The agents' own GitHub account, which agent shells use for gh and git push. "
            "status: its state (ready, needs_auth, unverified, wrong_account, not_installed), "
            "a named cause, and its login once verified. install: download CORSIA's pinned GitHub CLI from GitHub "
            "for CORSIA agents only. connect: create it if missing and "
            "start sign-in; returns a user_code and verification_uri for the person to enter "
            "in a browser signed in as the agents' GitHub account, never their own, or a "
            "named cause, with a next step when there is one (skill github, agent-account.md). "
            "check: read the sign-in and verify the account; repeat only while the sign-in "
            "is waiting; once it is over, do the top-level next first when one is set (it names an "
            "unchecked login to the person), then act on the account's state. sign_out: sign the "
            "account out; agent shells stay locked until it is connected again. Never run "
            "gh auth login in the shell."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": list(ACTIONS),
                           "description": "What to do with the agents' account."},
            },
            "required": ["action"],
            "additionalProperties": False,
        }

    async def execute(self, **kwargs: Any) -> str:
        from connections.vendor_accounts import AccountError

        action = kwargs.get("action")
        if action not in ACTIONS:
            return f"Error: action must be one of {', '.join(ACTIONS)}"
        handlers = {"status": _status, "install": _install, "connect": _connect, "check": _check, "sign_out": _sign_out}
        try:
            result = await handlers[action]()
        except AccountError as exc:
            return f"Error: {exc}"
        return ToolResultText(json.dumps(result, sort_keys=True), failed=_failed(action, result))
