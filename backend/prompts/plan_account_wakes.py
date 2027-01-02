"""What a parent is told when a worker's input is held for its account, split from
``prompts.plan_wakes``, which re-exports it so readers keep one import path."""

from __future__ import annotations

from typing import Literal

# Account notices retain the existing refusal event, with their own fixed copy.
ACCOUNT_HELD_CHIP = 'Delegated worker is waiting for its account'
ACCOUNT_PENDING_RESUME_CHIP = 'Delegated worker is waiting to resume'
ACCOUNT_READINESS_UNREAD = 'Its account readiness could not be read. Inspect the held work before taking action.'
ACCOUNT_PENDING_DETAIL = 'Its account is signed in; the input is waiting for its claim to resume.'
# Who can take each action: the user through a control ('user'), or the agent
# as written ('agent').
AccountActor = Literal['user', 'agent']
ACCOUNT_HOLD_COPY: dict[str, tuple[str, str, AccountActor]] = {
    'account_signed_out': ('it is signed out', 'Sign in to the permitted account through the account controls.', 'user'),
    'account_not_configured': ('no account is signed in for this vendor', 'Sign one in under Settings > Providers.', 'user'),
    'account_removed': ('the account was removed', 'Choose another permitted account if one is available; otherwise switch model.', 'user'),
    'account_project_denied': ('project policy does not permit the account', 'Restore the permitted project policy through an authorized control, or ask the user to restore it; otherwise the user can choose another permitted account if one is available, or switch model.', 'agent'),
    'project_policy_missing': ("the thread's project policy is missing", 'Restore the project or move the thread to a permitted project through an authorized control, or ask the user to do so.', 'agent'),
    'account_model_not_discovered': ('the selected model has not been discovered for this account', 'Verify the signed-in account through the account controls to discover its models.', 'user'),
    'account_runtime_pending': ("this account's runtime is not yet available", 'Inspect the held work and report the missing runtime capability; signing in again will not enable it.', 'agent'),
    'account_login_unverified': ("the account's current sign-in could not be verified", 'Verify the signed-in account through the account controls to obtain fresh account evidence.', 'user'),
    'codex_auth_projection_changed': ('the managed authentication link changed', 'Sign in again through the account controls so the old managed link can be cleaned up and fresh account evidence obtained.', 'user'),
    'codex_auth_source_missing': ('the authentication source is missing', 'Sign in again through the account controls to restore the source and obtain fresh account evidence.', 'user'),
}
ACCOUNT_HELD_WAKE_TEMPLATE = (
    '[CORSIA plan] The child delegated for {title} has input held for its account on'
    ' {model}: {phrase} ({cause}). Its plan and history are intact. Read delegate_status'
    ' and its current plan to inspect the held work. {action}'
    ' The user can cancel the held input in the inbox. Tell the user exactly what is needed,'
    " or return that need as review evidence from your own assigned plan task to your parent if you have no user route;"
    ' continue your other authorized work, and retain this same queued brief.'
    ' Do not resend it or re-delegate it. Policy actions require an available'
    ' scoped tool and prior authority; otherwise ask the user to act. If changing this same'
    " own child's model is already authorized, delegate_set_model to an exact permitted ready"
    ' and usage-usable selector is supported only when its current account and policy are usable.'
    ' Inspect any pending operation with delegate_status until its actual completion or failure;'
    ' after completion let canonical recovery claim the retained input, without a replacement'
    ' delegate_send. A same-vendor target whose account is still held has no recovery promise.'
    ' This is not a queued account rebind, implicit fallback or permission to change a persistent peer.'
)
ACCOUNT_PENDING_RESUME_WAKE_TEMPLATE = (
    '[CORSIA plan] The child delegated for {title} still has account-held input on {model}.'
    ' Its account is signed in; the input is waiting for its claim to resume. Its plan and history'
    ' are intact. Read delegate_status and its current plan to inspect the held work. Continue'
    ' your other authorized work and retain this same queued brief; canonical recovery must claim it.'
    ' Do not resend it, re-delegate it or change its model merely because the claim has not run.'
    ' The user can cancel the held input in the inbox. No recovery deadline is promised.'
)


def _account_copy(readiness):
    if not readiness:
        return None
    return ACCOUNT_HOLD_COPY.get(readiness['cause'])


def account_readiness_detail(readiness) -> str:
    """Live advisory detail, with no diagnostic identifier or guessed recovery route."""
    if readiness and readiness['ready']:
        return ACCOUNT_PENDING_DETAIL
    copy = _account_copy(readiness)
    return f'Its account is not ready: {copy[0]}. {copy[1]}' if copy else ACCOUNT_READINESS_UNREAD


def account_wake_fields(readiness):
    """Validated fixed cause/actions for the existing account refusal notice; never the turn's error text."""
    if readiness and readiness['ready']:
        return 'pending_resume', {}
    copy = _account_copy(readiness)
    if copy is None:
        return 'unready', {'phrase': 'its readiness could not be read',
                           'cause': 'account_readiness_unread', 'action': ACCOUNT_READINESS_UNREAD}
    phrase, action, actor = copy
    if actor == 'user':
        action = 'The user can ' + action[0].lower() + action[1:]
    return 'unready', {'phrase': phrase, 'cause': readiness['cause'], 'action': action}
