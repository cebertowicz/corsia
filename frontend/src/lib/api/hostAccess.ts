import { apiFetch } from './request';
export type HostAccessLeaseState =
	| 'reviewing'
	| 'awaiting_user'
	| 'activating'
	| 'active'
	| 'expired'
	| 'revoked'
	| 'blocked'
	| 'rejected';

export interface HostAccessReviewer {
	model: string;
	display_name: string | null;
	attestation: string | null;
}

export interface HostAccessApplicationReview {
	allowed?: boolean;
	reason?: string | null;
	attestation?: string | null;
	reviewer_display_name?: string | null;
	approval_mode?: 'manual' | 'automatic';
	[key: string]: unknown;
}

export interface HostAccessRepoPolicy {
	repo_name: string;
	repo_path: string;
	pinned_branch: string | null;
	protect_base_checkout: boolean;
}

export type HostAccessPolicyExceptionKind =
	| 'branch_pinning'
	| 'protected_base_checkout'
	| 'external_agent';

export interface HostAccessRepoPolicyException {
	repo_name: string;
	policy: 'branch_pinning' | 'protected_base_checkout';
	reason: string;
}

export interface HostAccessExternalAgentException {
	policy: 'external_agent';
	reason: string;
	command: string;
	working_directory: string;
}

export type HostAccessPolicyException =
	| HostAccessRepoPolicyException
	| HostAccessExternalAgentException;

export interface HostAccessLease {
	id: string;
	kind?: 'lease';
	root_thread_id: string;
	root_thread_title: string | null;
	state: HostAccessLeaseState;
	purpose: string;
	plan: string[];
	requested_duration_seconds: number;
	expected_resources: string | null;
	persistent_effects: string | null;
	rollback_plan: string | null;
	forbidden_effects: string | null;
	requesting_project_id: string | null;
	repo_policy_snapshot: HostAccessRepoPolicy[];
	repo_policy_hash: string;
	requested_policy_exceptions: HostAccessPolicyException[];
	/** The saved items a command under this access gets: each one's short name and label. */
	saved_items?: { name: string; label: string }[];
	application_hash: string;
	revision: number;
	decision_capability?: string;
	reviewer_model: string | null;
	reviewer: HostAccessReviewer | null;
	application_review_result: HostAccessApplicationReview | null;
	expires_at: string | null;
	terminal_reason: string | null;
	created_at: string;
	updated_at: string;
}

export interface HostAccessScript {
	id: string;
	kind: 'script';
	state: 'awaiting_user';
	thread_id: string;
	root_thread_id: string;
	application_hash: string;
	script_name: string;
	script_path: string;
	script_chat: string | null;
	trigger: { cadence_seconds: number | null };
	purpose: string;
	user_request: string;
	reviewer_reason: string;
	created_at: string;
	updated_at: string;
	decision_capability?: string;
	/** The rules that may start the script, as loaded; an approval holds only while they still match. */
	rules_hash: string;
	/** The saved items the script uses: each one's label, and the only place it is sent, or null when given to the script. */
	saved_items: { label: string; place: string | null }[];
	/** The rules that may start the script, as stored: what starts it, and the chat that set it up when known. */
	rules?: HostAccessScriptRule[];
}

export interface HostAccessScriptRule {
	connector: string;
	event_type: string;
	match: { field: string; op: string; value: unknown }[];
	written_by: string | null;
	/** What a person reads for the source, the event and each tested field, where the source declares it. */
	source_label?: string | null;
	event_label?: string | null;
	field_labels?: Record<string, string>;
	/** A true/false field read as a phrase for each value: [when true, when false]. */
	field_phrases?: Record<string, [string, string]>;
	/** A tested value the source names in words (a role code, a project's id), by field, then by the value as text. */
	value_labels?: Record<string, Record<string, string>>;
}

/**
 * An agent's request to have a saved login filled into a page, and once the
 * person approves it, the timed grant. It is not a host-access lease: it shares
 * only this approval surface, so code reading the list branches on `kind`.
 */
export interface HostAccessFill {
	id: string;
	kind: 'fill';
	state: 'awaiting_user' | 'active';
	thread_id: string;
	root_thread_id: string;
	agent: string;
	/** Visible agent whose scope a standing choice changes. */
	root_agent: string;
	site: string;
	/**
	 * The site's registrable domain (Public Suffix List). A host with none, such as an IP address, is its own
	 * domain; null only when the site has no host.
	 */
	domain: string | null;
	/** What is filled: a saved login, or a saved item (a Settings › Credentials entry). The panel reads only this. */
	fill_kind: 'login' | 'item';
	/** The saved login's username; empty for a saved item. */
	username: string;
	/** A saved item's label (not a login), shown instead of a username; null for a saved login. */
	item_label: string | null;
	/** No standing choice existed when this request was raised. */
	choice_unset: boolean;
	revision: number;
	application_hash: string;
	max_duration_seconds: number;
	/** The time the agent's task needs, where the drawer's choice starts; never a standing grant. */
	requested_duration_seconds: number | null;
	duration_seconds: number | null;
	/** The person chose "Until I turn it off": active with no deadline, so no countdown. */
	standing: boolean;
	expires_at: string | null;
	created_at: string;
	updated_at: string;
	decision_capability?: string;
}

/** A fill approval's choice: whole seconds, or until the person revokes it. Only the person makes it. */
export type FillChoice = number | 'until_revoked';

export type HostAccessItem = HostAccessLease | HostAccessScript | HostAccessFill;

/** An item that runs for a set time once approved. */
export type HostAccessTimed = HostAccessLease | HostAccessFill;

export interface HostAccessLeaseList {
	leases: HostAccessItem[];
}

export type HostAccessLeaseDecision = 'approve' | 'reject' | 'revoke';

export interface HostAccessLeaseListFilter {
	rootThreadId?: string;
	nonterminalOnly?: boolean;
}

export class HostAccessApiError extends Error {
	constructor(
		message: string,
		readonly status: number,
	) {
		super(message);
		this.name = 'HostAccessApiError';
	}
}

async function responseJson<T>(response: Response): Promise<T> {
	if (!response.ok) {
		const body = await response.json().catch(() => null);
		const detail = (
			body
			&& typeof body === 'object'
			&& 'detail' in body
			&& typeof body.detail === 'string'
		) ? body.detail : `Host access request failed (${response.status})`;
		throw new HostAccessApiError(detail, response.status);
	}
	return response.json() as Promise<T>;
}

export async function fetchHostAccessLeases(
	signal?: AbortSignal,
	filter?: HostAccessLeaseListFilter,
): Promise<HostAccessLeaseList> {
	const query = new URLSearchParams();
	if (filter?.rootThreadId) query.set('root_thread_id', filter.rootThreadId);
	if (filter?.nonterminalOnly) query.set('nonterminal_only', 'true');
	const endpoint = query.size
		? `/api/host-access/leases?${query.toString()}`
		: '/api/host-access/leases';
	const response = await apiFetch(endpoint, {
		headers: { 'X-CORSIA-Interactive-UI': '1' },
		signal,
	});
	return responseJson<HostAccessLeaseList>(response);
}

const DECISION_PATH = { script: 'scripts/', fill: 'fills/' } as const;

export async function decideHostAccessLease(
	lease: HostAccessItem,
	decision: HostAccessLeaseDecision,
	/** A fill approval's duration, which the person picks; nothing else takes one. */
	durationSeconds?: FillChoice,
): Promise<HostAccessLease> {
	const prefix = lease.kind === 'script' || lease.kind === 'fill' ? DECISION_PATH[lease.kind] : '';
	const response = await apiFetch(
		`/api/host-access/leases/${prefix}${encodeURIComponent(lease.id)}/${decision}`,
		{
			method: 'POST',
			headers: {
				'Content-Type': 'application/json',
				'X-CORSIA-User-Decision': lease.decision_capability ?? '',
			},
			body: JSON.stringify({
				...(lease.kind === 'script' ? { rules_hash: lease.rules_hash } : { revision: lease.revision }),
				application_hash: lease.application_hash,
				...(lease.kind === 'fill' && decision === 'approve'
					? (durationSeconds === 'until_revoked' ? { until_revoked: true } : { duration_seconds: durationSeconds })
					: {}),
			}),
		},
	);
	return responseJson<HostAccessLease>(response);
}
