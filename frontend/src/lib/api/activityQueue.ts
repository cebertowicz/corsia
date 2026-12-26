import { apiFetch } from './request';
import type { HostAccessFill } from './hostAccess';
import type { AttentionRenderer, AttentionSource, DecisionDetail, HeldReplyDetail } from './attentionQueue';

/**
 * Activity's view of the same queue (`view=activity`): two lists. Your tasks holds every kind waiting on the person,
 * in the order the scope's ranker set; Notifications holds one row per document, or closed task or decision, with unread
 * replies to the person's comments, newest reply first, never ranked. Only Activity reads this view; the plan pane reads the default view,
 * whose rows and renderers are unchanged. A person's waiting saved-login or saved-item fill approval is a task row of
 * kind `approval`; its detail is the host-access fill the chat's approval panel draws.
 */
export type ActivityKind = 'review' | 'decision' | 'task' | 'document' | 'replies' | 'message' | 'draft' | 'approval';

/** What the pane opens: a document (at a comment), or nothing (the kind's own panel). */
export type ActivityOpen = { artifact_id: string; comment_id?: string } | { path: string; artifact_id: string | null } | null;

export interface ActivityRank {
	position: number;
	/** One line, written for the person, saying why the item sits where it does. */
	reason: string;
	ranked_by: string;
	ranked_at: string;
}

export interface ActivityRanker {
	thread_id: string;
	label: string;
}

/** A document or image waiting for the person's approval; the document's own review bar answers it. */
export interface ActivityReviewDetail {
	artifact_id: string;
	round?: number | null;
	/** Unread replies to the person's comments on the document under review; absent when there are none. */
	unread_replies?: number;
}

/** A plan step only the person can do; Done settles it as the person's step Done does. */
export interface ActivityTaskDetail {
	plan_id: string;
	node_id: string;
	revision: number;
	/** The step's instructions, when the step carries them. */
	description?: string | null;
	/** The thread whose shared browser opened this step, when it is a browser step. */
	browser_thread_id?: string;
	/** Unread answers to the person's comments on it; absent when there are none. */
	unread_replies?: number;
	/** The document whose waiting comments this task stands for: reading them or Dismiss all ends it, never Done. */
	comment_artifact_id?: string;
}

/** A closed task or decision (`item`, its Activity key) whose comments have unread answers, up to `latest_answer_id`. */
export interface ActivityRepliesDetail {
	item: string;
	unread: number;
	latest_answer_id: string;
	agents: string[];
}

/**
 * A document where agents answered the person's comments. `unread` is the document's unread set, the one its pane
 * and jump button count; Done marks through `latest_reply_id`, the newest counted unread comment or reply, so later items stay unread.
 */
export interface ActivityDocumentDetail {
	artifact_id: string;
	unread: number;
	latest_reply_id: string;
	/** The agents who replied, newest first. */
	agents: string[];
	threads: { root_id: string; reply_id: string }[];
}

/** Where an item sits in Your tasks: Today, or Later (set aside or dated ahead). */
export type ActivityPlace = 'today' | 'later';

/**
 * Who put an item where it is and why, as the read gives it. `by`: the person, the ranking lead, the asking agent, or
 * the agent that set its own work aside. `reason`: `today`, `until` (a day ahead), `back_today` (his day is today),
 * `set_aside`, `due` (the asker's day), `overdue`, `agent_later` or `pulled_up`. `date` is a `YYYY-MM-DD` day in the
 * person's zone; `note` is the lead's reason, or the agent's name (and reason) for `agent_later`.
 */
export interface ActivityPlaceReason {
	by: 'person' | 'lead' | 'asker' | 'agent' | null;
	reason: string | null;
	date?: string;
	note?: string;
}

export interface ActivityQueueItem {
	/** Stable across reads; what the ranker writes. */
	key: string;
	external_id: string;
	renderer: AttentionRenderer | 'review' | 'task' | 'document' | 'replies' | 'draft' | 'approval';
	kind: ActivityKind;
	title: string;
	raised_at: string | null;
	source: AttentionSource;
	open: ActivityOpen;
	rank: ActivityRank | null;
	/** Absent from an older server: the row is in Today. */
	place?: ActivityPlace;
	place_reason?: ActivityPlaceReason | null;
	/** Days past the asker's due day (0 = due today); null or absent when there is no due day or it is ahead. */
	overdue_days?: number | null;
	detail:
		| DecisionDetail
		| HeldReplyDetail
		| ActivityReviewDetail
		| ActivityTaskDetail
		| ActivityDocumentDetail
		| ActivityRepliesDetail
		| HostAccessFill
		| { artifact_id: string | null; missing?: boolean; unconfirmed?: boolean; unread_replies?: number };
}

export interface ActivityQueue {
	/** Today's tasks: every count of Activity tasks the app shows reads this one. */
	count: number;
	/** Tasks in Later, collapsed under Today. */
	laterCount: number;
	/** Today first, in the ranker's order; then Later, dated rows by date, then the rest in the ranker's order. */
	items: ActivityQueueItem[];
	/** When the next item comes back or its overdue count moves on, in server time; null when nothing is dated. */
	nextChangeAt: string | null;
	/** The server's clock when it answered, for the client's skew. */
	serverNow: string | null;
	/** The person's stored zone: day labels read in it. */
	timeZone: string | null;
	/** Who ranks this scope; its chat opens from the list header. */
	ranker: ActivityRanker | null;
	/** Documents with unread replies to the person's comments, newest reply first. */
	notifications: { count: number; items: ActivityQueueItem[] };
}

/**
 * A read the server answered but that can't be shown: a refusal or failure status, or a body that isn't Activity's
 * view. It carries the status so the view can tell it from a request that never reached the server.
 */
export class ActivityQueueError extends Error {
	constructor(readonly status: number) {
		super(`HTTP ${status}`);
	}
}

const isObject = (value: unknown): value is Record<string, unknown> =>
	!!value && typeof value === 'object' && !Array.isArray(value);
const isString = (value: unknown): value is string => typeof value === 'string';

/** The fields every row is read by: the list keys and labels a row by these, the pane picks its kind's panel. */
function isRow(value: unknown): value is ActivityQueueItem {
	return isObject(value)
		&& isString(value.key)
		&& isString(value.kind)
		&& isString(value.title)
		&& isObject(value.source)
		&& isString(value.source.thread_label);
}

function isList(value: unknown): value is { count?: number; items: ActivityQueueItem[] } {
	return isObject(value) && Array.isArray(value.items) && value.items.every(isRow);
}

/** The queue as the server sends it, before the client reads it into ActivityQueue. */
export type QueueBody = {
	count?: number; today_count?: number; later_count?: number; items: ActivityQueueItem[]; ranker?: ActivityRanker | null;
	notifications?: { count?: number; items: ActivityQueueItem[] };
	next_change_at?: string | null; server_now?: string | null; time_zone?: string | null;
};

function isActivityQueue(value: unknown): value is QueueBody {
	if (!isList(value)) return false;
	const notifications = (value as Record<string, unknown>).notifications;
	return notifications === undefined || isList(notifications);
}

export async function fetchActivityQueue(projectId: string | null, signal?: AbortSignal): Promise<ActivityQueue> {
	const query = new URLSearchParams({ view: 'activity' });
	if (projectId) query.set('project_id', projectId);
	const url = `/api/attention/queue?${query.toString()}`;
	// The person's own app: an approval row carries what its Approve needs only for this caller.
	const res = await apiFetch(url, { headers: { 'X-CORSIA-Interactive-UI': '1' }, ...(signal ? { signal } : {}) });
	if (!res.ok) throw new ActivityQueueError(res.status);
	const data: unknown = await res.json().catch(() => null);
	// Anything else is not this view (an older server's queue, or a broken body): it shows as a failed read, never as
	// an empty list.
	if (!isActivityQueue(data)) throw new ActivityQueueError(res.status);
	const notes: { count?: number; items: ActivityQueueItem[] } = data.notifications ?? { items: [] };
	const later = data.items.filter((item) => item.place === 'later').length;
	return {
		// The server orders and counts; an older server sends no placement, and every row is Today.
		count: data.today_count ?? (data.count ?? data.items.length) - later,
		laterCount: data.later_count ?? later,
		items: data.items,
		ranker: data.ranker ?? null,
		notifications: { count: notes.count ?? notes.items.length, items: notes.items },
		nextChangeAt: data.next_change_at ?? null,
		serverNow: data.server_now ?? null,
		timeZone: data.time_zone ?? null,
	};
}

/** A move the server refused: its own message, for the line the person sees; empty when it gave none. */
export class ActivityMoveError extends Error {
	constructor(readonly status: number, message: string) {
		super(message);
	}
}

async function refusal(res: Response): Promise<ActivityMoveError> {
	const body: unknown = await res.json().catch(() => null);
	const detail = isObject(body) ? body.detail : null;
	const message = isString(detail) ? detail : isObject(detail) && isString(detail.message) ? detail.message : null;
	return new ActivityMoveError(res.status, message ?? '');
}

async function post(url: string, body: unknown): Promise<Response> {
	return apiFetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
}

/** What a move replaced; sending it back to `restoreAsk` is the Undo. */
export type ReplacedSide = Record<string, unknown>;

/** The latest read of each plan row's ask that hasn't answered, by node. `current`: no move was sent or saved since. */
const askReads = new Map<string, { answer: Promise<NodeAsk>; revision?: number; current: boolean }>();

/** Sends a change to where an ask sits. A read that began before it was saved may answer with the old place. */
async function postPlace(url: string, body: unknown): Promise<Response> {
	const outdate = () => askReads.forEach((read) => { read.current = false; });
	outdate();
	try {
		return await post(url, body);
	} finally {
		outdate();
	}
}

/**
 * The person moves one ask: `later` (with `until`, a `YYYY-MM-DD` day in their zone), `today`, or null to follow the
 * other sides again. Throws `ActivityMoveError` with the server's message on a refusal.
 */
export async function moveAsk(key: string, place: ActivityPlace | null, until?: string): Promise<ReplacedSide> {
	const res = await postPlace('/api/attention/places', { key, place, ...(until ? { until } : {}) });
	if (!res.ok) throw await refusal(res);
	const data: unknown = await res.json().catch(() => null);
	return isObject(data) && isObject(data.replaced) ? data.replaced : {};
}

/** Undo: writes back exactly the side a move replaced. */
export async function restoreAsk(key: string, side: ReplacedSide): Promise<void> {
	const res = await postPlace('/api/attention/places/restore', { key, side });
	if (!res.ok) throw await refusal(res);
}

/** The Activity ask a plan row stands for, and the plan row's revision; `ask` is null when the row is no ask. */
export interface NodeAsk {
	ask: { key: string; place: ActivityPlace } | null;
	nodeRevision: number | null;
	serverNow: string | null;
	timeZone: string | null;
}

/**
 * Reads a plan row's ask as its menu opens: only the server names the key, and a move changes no plan revision. One read
 * per row runs at a time: asking again joins it, or reads once more after it when a move or a new `revision` of the row
 * may have changed the answer. Nothing is kept once it answers.
 */
export function readNodeAsk(nodeId: string, revision?: number): Promise<NodeAsk> {
	const running = askReads.get(nodeId);
	if (running?.current && running.revision === revision) return running.answer;
	const send = () => fetchNodeAsk(nodeId);
	const answer = (running ? running.answer.then(send, send) : send()).finally(() => {
		if (askReads.get(nodeId)?.answer === answer) askReads.delete(nodeId);
	});
	askReads.set(nodeId, { answer, revision, current: true });
	return answer;
}

async function fetchNodeAsk(nodeId: string): Promise<NodeAsk> {
	const res = await apiFetch(`/api/attention/places/nodes/${encodeURIComponent(nodeId)}`);
	const data: unknown = res.ok ? await res.json().catch(() => null) : null;
	if (!isObject(data)) throw new ActivityQueueError(res.status);
	const ask = data.ask;
	return {
		ask: isObject(ask) && isString(ask.key) ? { key: ask.key, place: ask.place === 'later' ? 'later' : 'today' } : null,
		nodeRevision: typeof data.node_revision === 'number' ? data.node_revision : null,
		serverNow: isString(data.server_now) ? data.server_now : null,
		timeZone: isString(data.time_zone) ? data.time_zone : null,
	};
}

/** The person's own browser zone, sent only from their own tap or key. */
export async function putTimeZone(timeZone: string): Promise<void> {
	const res = await apiFetch('/api/me/time-zone', {
		method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ time_zone: timeZone }),
	});
	if (!res.ok) throw new ActivityQueueError(res.status);
}

/**
 * Reads one task or decision by its Activity key, open or closed, with nothing to act on it with; null when it is gone or
 * not the person's. Throws on any other failure.
 */
export async function fetchActivityItem(key: string): Promise<ActivityQueueItem | null> {
	const res = await apiFetch(`/api/attention/items/${encodeURIComponent(key)}`);
	if (res.status === 404) return null;
	const data: unknown = res.ok ? await res.json().catch(() => null) : null;
	if (!isRow(data)) throw new ActivityQueueError(res.status);
	return data as ActivityQueueItem;
}

export type DocumentRead = { artifact_id: string; through_reply_id: string };
export type ItemRead = { item: string; thread_id: string; through_answer_id: string };

/**
 * Marks documents, and closed items, read up to the reply the person was shown: Done, a dismissed row, and Mark all read
 * all use this one call. It throws on any failure, and the caller shows its own line.
 */
export async function markDocumentsRead(documents: DocumentRead[], items: ItemRead[] = []): Promise<void> {
	const res = await apiFetch('/api/attention/notifications/read', {
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify({ documents, ...(items.length ? { items } : {}) }),
	});
	if (!res.ok) throw new ActivityQueueError(res.status);
}
