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

/** A failed press: its line, and the request as the person saw it when they pressed. */
export interface DecisionNotice {
	pressed: HostAccessItem;
	decision: HostAccessLeaseDecision;
	message: string;
}

export interface DecisionFailure {
	/** The one line the drawer shows for the failed press. */
	notice: string;
	/** Read the request list again: always with a new read, or, for `running`, with one that is already under way if there is one. */
	refresh: boolean | 'running';
	/** The request changed since it was read (409), so the same press can't go through. */
	changed: boolean;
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
	if (status === 409) return { notice: changedLine(decision, kind), refresh: true, changed: true, gone: false };
	// Gone: one line saying so, then the list without it. On Approve a saved login keeps the server's line for
	// its closed request and any other kind says Approve failed; Reject, Deny and Revoke never show server text.
	if (status === 404) {
		if (decision !== 'approve') return { notice: closedLine(decision, kind), refresh: true, changed: false, gone: true };
		const serverLine = kind === 'fill' && caught instanceof HostAccessApiError ? caught.message : APPROVE_FAILED;
		return { notice: serverLine, refresh: true, changed: false, gone: true };
	}
	// Any other refusal, a server error or no connection: the button stays on to try again. A 403 mostly means that
	// CORSIA restarted since the list was read, so only a press on the list read again can go through. The restart also
	// makes the chat read the list as it reconnects, and that read serves as well.
	return { notice: failedLine(decision, kind), refresh: status === 403 && 'running', changed: false, gone: false };
}

/** Every value a decision sends back to say which details the person saw. */
function details(item: HostAccessItem): string {
	return JSON.stringify([item.application_hash, item.kind === 'script' ? item.rules_hash : item.revision]);
}

/** Whether two reads of a request show the person the same details, whatever else about it differs. */
export function sameDetails(one: HostAccessItem, other: HostAccessItem): boolean {
	return details(one) === details(other);
}

/**
 * The line a drawer shows for its last failed press, worked out from the request as it is listed now: whichever read
 * brings other details, the line asks for a review instead of saying Try again. Once the request has moved to another
 * state (approved after all, say), the press it speaks of is over and there is no line.
 */
export function noticeLine(notice: DecisionNotice | null, item: HostAccessItem): string | null {
	if (notice?.pressed.id !== item.id || notice.pressed.state !== item.state) return null;
	return sameDetails(notice.pressed, item) ? notice.message : changedLine(notice.decision, item.kind);
}
