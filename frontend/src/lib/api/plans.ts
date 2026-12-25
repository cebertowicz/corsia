/**
 * Operator plan API client — typed reads over the P4 rollup contract
 * (`backend/plans/operator_projection.py`) plus the existing generic
 * mutation action. ETag-aware; ETag/GET stays the sole truth source. A 2xx
 * body is admitted only once its decoder proves it is the envelope
 * (`plansDecode`); anything else is a failed read, reported as one.
 */
import type { ActivityIndexReadOutcome } from './activityIndexTypes';
import { decodeActivityIndexEnvelope } from './activityIndexDecode';
import type { OperatorNodeAction, OperatorReadOutcome } from './plansTypes';
import { decodeOperatorEnvelope } from './plansDecode';
import { measureServerClock, onClientClock } from './planClock';

export * from './activityIndexTypes';
export * from './plansCostTypes';
export * from './plansExecutionTypes';
export * from './plansTypes';
export type { OperatorFoldLevel } from './plansFolded';


import { conditionalHeaders, readPlan, safeErrorMessage } from './planRead';
import { apiFetch } from './request';
async function readOperator(
	url: string,
	etag: string | null | undefined,
): Promise<OperatorReadOutcome> {
	const outcome = await readPlan(url, etag, decodeOperatorEnvelope);
	if (outcome.status === 'fresh') {
		measureServerClock(outcome.payload.as_of, Date.now());
		onClientClock(outcome.payload.plans);
	}
	return outcome;
}

async function readActivityIndex(
	url: string,
	etag: string | null | undefined,
): Promise<ActivityIndexReadOutcome> {
	return readPlan(url, etag, decodeActivityIndexEnvelope);
}


export type PlanLifecycleOperation = 'pause' | 'resume';
export type PlanLifecycleMutationOutcome =
	| { status: 'success' }
	| { status: 'conflict'; detail?: string }
	| { status: 'forbidden' }
	/**
	 * `refused`: the server answered 422 with its own reason, which pressing again won't change.
	 * `reference`: the id the server logged a failure of its own under, for the surface that reports it to show.
	 */
	| { status: 'error'; message: string; refused?: true; reference?: string };

/** Post one audited, revision-safe plan mutation as the authenticated user. */
async function postPlanMutation(
	planId: string,
	body: { operation: string; mutation_id: string; params: Record<string, unknown> },
	failure: string,
	showRefusal = false,
): Promise<PlanLifecycleMutationOutcome> {
	let res: Response;
	try {
		res = await apiFetch(`/api/plans/${encodeURIComponent(planId)}/mutations`, {
			method: 'POST',
			headers: {
				'Content-Type': 'application/json',
			},
			body: JSON.stringify(body),
		});
	} catch {
		return { status: 'error', message: failure };
	}
	if (res.ok) return { status: 'success' };
	if (res.status === 403) return { status: 'forbidden' };
	// A mutation the server refuses names its own reason (409 moved, 422 refused),
	// written for the person who sent it; a generic line would only hide it.
	// A failure of the server's own (5xx) is logged under a reference its response carries; the message stays generic.
	const answer = showRefusal || res.status >= 500 ? await errorBody(res) : {};
	const detail = showRefusal ? answer.detail : undefined;
	if (res.status === 409) return { status: 'conflict', detail };
	if (res.status === 422 && detail) return { status: 'error', message: detail, refused: true };
	const reference = res.status >= 500 ? answer.reference : undefined;
	return { status: 'error', message: safeErrorMessage(res.status), ...(reference ? { reference } : {}) };
}

async function errorBody(res: Response): Promise<{ detail?: string; reference?: string }> {
	try {
		const body = (await res.json()) as { detail?: unknown; reference?: unknown } | null;
		const text = (value: unknown) => (typeof value === 'string' && value.trim() ? value : undefined);
		return { detail: text(body?.detail), reference: text(body?.reference) };
	} catch {
		return {};
	}
}

/** Apply one closed, revision-safe whole-plan lifecycle mutation. */
export async function mutatePlanLifecycle(
	planId: string,
	operation: PlanLifecycleOperation,
	expectedRevision: number,
	mutationId: string,
): Promise<PlanLifecycleMutationOutcome> {
	return postPlanMutation(planId, {
		operation,
		mutation_id: mutationId,
		params: { expected_revision: expectedRevision },
	}, 'Couldn’t update this plan.');
}

/** Apply the user's control on a task: Mark done, Pause, Resume, Won't do (with its reason) or a move (with its place). */
export async function mutateUserTask(
	planId: string,
	operation: OperatorNodeAction,
	nodeId: string,
	expectedRevision: number,
	mutationId: string,
	reason?: string,
	orderKey?: number,
): Promise<PlanLifecycleMutationOutcome> {
	return postPlanMutation(planId, {
		operation,
		mutation_id: mutationId,
		params: {
			node_id: nodeId,
			expected_revision: expectedRevision,
			...(reason ? { reason } : {}),
			...(orderKey === undefined ? {} : { order_key: orderKey }),
		},
	}, 'Couldn’t update this task.', true);
}


export async function readActivityWorkspace(etag?: string | null,
): Promise<ActivityIndexReadOutcome> {
	return readActivityIndex('/api/plans/activity/scopes/workspace', etag);
}

export async function readActivityProject(projectId: string, etag?: string | null,
): Promise<ActivityIndexReadOutcome> {
	return readActivityIndex(
		`/api/plans/activity/scopes/projects/${encodeURIComponent(projectId)}`,
		etag,
	);
}

export async function readOperatorWorkspace(etag?: string | null,
): Promise<OperatorReadOutcome> {
	return readOperator('/api/plans/operator/scopes/workspace', etag);
}

export async function readOperatorProject(projectId: string, etag?: string | null,
): Promise<OperatorReadOutcome> {
	return readOperator(
		`/api/plans/operator/scopes/projects/${encodeURIComponent(projectId)}`,
		etag,
	);
}

export async function readOperatorThread(threadId: string, etag?: string | null,
): Promise<OperatorReadOutcome> {
	return readOperator(`/api/plans/operator/threads/${encodeURIComponent(threadId)}`, etag);
}

/**
 * Report that the pane showed this thread's plan: everything settled by
 * `seenThrough` was on screen. The server only moves it forward. False when
 * the report did not land.
 */
export async function recordThreadPlanSeen(threadId: string, seenThrough: string): Promise<boolean> {
	try {
		const res = await apiFetch(`/api/plans/operator/threads/${encodeURIComponent(threadId)}/seen`, {
			method: 'POST',
			headers: { 'Content-Type': 'application/json' },
			body: JSON.stringify({ seen_through: seenThrough }),
		});
		return res.ok;
	} catch {
		return false;
	}
}

export async function readOperatorChild(nodeId: string, etag?: string | null,
): Promise<OperatorReadOutcome> {
	return readOperator(`/api/plans/operator/nodes/${encodeURIComponent(nodeId)}/child`, etag);
}

/** The chat list's word for a thread (#2220); the server derives it from canonical plan and lease state. */
export type ThreadPlanState = 'moving' | 'needs_input' | 'blocked_on_you' | 'failed' | 'waiting' | 'paused' | 'idle';
export type { OperatorWait as ThreadPlanWait } from './plansTypes';
export type ThreadAttentionKind = 'decision' | 'review' | 'access' | 'hold' | 'failed';
export interface ThreadAttentionItem {
	kind: ThreadAttentionKind;
	title: string;
	node_id: string | null;
}
export interface ThreadLatestUpdate {
	kind: 'marked' | 'done' | 'done_follow_up' | 'failed' | 'closed' | 'blocked';
	summary: string | null;
}

export interface ThreadPlanStateEntry {
	state: ThreadPlanState;
	/** The plan header's own label for the marker's title; null when the plan row alone decided. */
	label_key: string | null;
	/** The plan is paused, even when an independent access request outranks the pause. */
	paused: boolean;
	/** Every item represented by the row's single highest-precedence mark. */
	attention_items: ThreadAttentionItem[];
	/** The canonical newest update's bounded sidebar copy; null when its marked message is unavailable. */
	latest_update?: ThreadLatestUpdate | null;
	/** An update arrived since the user's last visit, or they marked it unread; the server's seen state. */
	has_update?: boolean;
	/** The user has opened the thread, so Mark read/unread has a record to write. */
	opened?: boolean;
	/** Plan fact: finished work, nothing open, not paused (AS16). The row also checks activity and higher marks. */
	settled?: boolean;
	/** The earliest outside wait while `state` is 'waiting' (EW3); absent otherwise. */
	wait?: import('./plansTypes').OperatorWait | null;
	/** When the earliest set-aside work comes back, while every wait is set aside (EW7); absent otherwise. */
	set_aside_until?: string | null;
}

/** Mark a thread read (seen through now) or unread on every device. False when the server refused it. */
export async function markThreadSeen(threadId: string, unread: boolean): Promise<boolean> {
	try {
		const res = await apiFetch(`/api/threads/${encodeURIComponent(threadId)}/seen`, {
			method: 'POST',
			headers: { 'Content-Type': 'application/json' },
			body: JSON.stringify({ unread }),
		});
		return res.ok;
	} catch {
		return false;
	}
}

/** One batched read of each named thread's state; an absent thread is idle. Null when the read failed. */
export async function readThreadPlanStates(
	threadIds: string[],
): Promise<Record<string, ThreadPlanStateEntry> | null> {
	const ids = threadIds.map(encodeURIComponent).join(',');
	try {
		const res = await apiFetch(`/api/plans/operator/thread-states?ids=${ids}`, conditionalHeaders(null));
		if (!res.ok) return null;
		const body = (await res.json()) as { states?: unknown } | null;
		const states = body?.states;
		return states && typeof states === 'object' ? (states as Record<string, ThreadPlanStateEntry>) : null;
	} catch {
		return null;
	}
}
