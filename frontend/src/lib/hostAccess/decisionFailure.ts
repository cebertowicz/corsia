import { HostAccessApiError, type HostAccessItem, type HostAccessLeaseDecision } from '$lib/api/hostAccess';

/** A decision refused because the request changed since it was read (409): host access and saved logins. */
export const NEW_DETAILS = 'This request has new details. Review them, then approve or reject it.';
/** The same for a script request, whose refusal is Deny. */
export const NEW_DETAILS_SCRIPT = 'This request has new details. Review them, then approve or deny it.';
/** A Revoke refused because the approval changed since it was read (409). */
export const APPROVAL_CHANGED = 'This approval has changed. Check it, then revoke it if you still need to.';
/** A decision that failed any other way (a refusal, a server error, no connection); its button stays on. */
export const APPROVE_FAILED = 'Couldn’t approve the request. Try again.';
export const REJECT_FAILED = 'Couldn’t reject the request. Try again.';
export const DENY_FAILED = 'Couldn’t deny the request. Try again.';
export const REVOKE_FAILED = 'Couldn’t revoke the approval. Try again.';
/** A Reject, Deny or Revoke on a request or approval already gone (404). */
export const REJECT_CLOSED = 'This request is closed, so there’s nothing to reject.';
export const DENY_CLOSED = 'This request is closed, so there’s nothing to deny.';
export const REVOKE_ENDED = 'This approval has ended, so there’s nothing to revoke.';

export interface DecisionFailure {
	/** The one line the drawer shows for the failed press. */
	notice: string;
	/** Read the request list again. */
	refresh: boolean;
	/** The key this decision carried may be from before a restart (403): the next press needs the list read again first. */
	stale: boolean;
	/** The request or approval was already gone (404). */
	gone: boolean;
}

function changedLine(decision: HostAccessLeaseDecision, kind: HostAccessItem['kind']): string {
	if (decision === 'revoke') return APPROVAL_CHANGED;
	return kind === 'script' ? NEW_DETAILS_SCRIPT : NEW_DETAILS;
}

function failedLine(decision: HostAccessLeaseDecision, kind: HostAccessItem['kind']): string {
	if (decision === 'approve') return APPROVE_FAILED;
	if (decision === 'revoke') return REVOKE_FAILED;
	return kind === 'script' ? DENY_FAILED : REJECT_FAILED;
}

function closedLine(decision: HostAccessLeaseDecision, kind: HostAccessItem['kind']): string {
	if (decision === 'revoke') return REVOKE_ENDED;
	return kind === 'script' ? DENY_CLOSED : REJECT_CLOSED;
}

/**
 * What the person sees, and what the control does next, when a decision on a request fails. One line per
 * failed press, never the server's own words except a gone saved login's on Approve; a failed press never
 * marks the list as unchecked, so the could-not-check line stays for its own case.
 */
export function decisionFailure(
	caught: unknown,
	decision: HostAccessLeaseDecision,
	kind: HostAccessItem['kind'],
): DecisionFailure {
	const status = caught instanceof HostAccessApiError ? caught.status : null;
	// The request changed since it was read: say so and read it again.
	if (status === 409) return { notice: changedLine(decision, kind), refresh: true, stale: false, gone: false };
	// Gone: one line saying so, then the list without it. On Approve a saved login keeps the server's line for
	// its closed request and any other kind says Approve failed; Reject, Deny and Revoke never show server text.
	if (status === 404) {
		if (decision !== 'approve') return { notice: closedLine(decision, kind), refresh: true, stale: false, gone: true };
		const serverLine = kind === 'fill' && caught instanceof HostAccessApiError ? caught.message : APPROVE_FAILED;
		return { notice: serverLine, refresh: true, stale: false, gone: true };
	}
	// Any other refusal, a server error or no connection: the button stays on to try again.
	return { notice: failedLine(decision, kind), refresh: false, stale: status === 403, gone: false };
}

/**
 * A request that a 403 refused, as it is listed now, so the next press can decide it with its new key. When it has
 * left the list, or its details are no longer the ones the person saw, this fails as gone (404) or out of date (409).
 */
export function listedAgain(refused: HostAccessItem, items: HostAccessItem[]): HostAccessItem {
	const shown = (item: HostAccessItem) => JSON.stringify([item.application_hash, item.kind === 'script' ? item.rules_hash : item.revision]);
	const listed = items.find((item) => item.id === refused.id);
	if (!listed) throw new HostAccessApiError('This request is closed.', 404);
	if (shown(listed) !== shown(refused)) throw new HostAccessApiError('This request has changed.', 409);
	return listed;
}
