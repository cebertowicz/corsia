import { documentCommentDeliveryPolicy } from '$lib/commentDeliveryPreference';
import { docOpenFailure } from '$lib/docOpenRefusal';
import type { PaneData } from './artifactPane';
import type { ArtifactRow, DocContent, DocRevision } from './docTypes';
import type { DocumentFreshness } from '$lib/docFreshness';
import type { CommentList, ImageRegion, ServerComment } from './docCommentTypes';
import { apiFetch } from './request';
import { COMMENT_POST_TIMEOUT_MS, readWithin } from './boundedRequest';
import { noteServerTiming, timed, timingHeaders } from '$lib/stores/commentPostTiming';

export { COMMENT_POST_TIMEOUT_MS, fetchWithTimeout, PostTimeoutError } from './boundedRequest';

export type { ArtifactRow, DocContent, DocRevision } from './docTypes';
export type { Acknowledger, CommentFeedback, CommentList, ImageRegion, ServerComment } from './docCommentTypes';

/** A refused request. Its message stays "<status> <body>"; `kind` is the server's stable reason and `reference` its log reference, when it gives them. */
export class RequestRefused extends Error {
	constructor(message: string, readonly kind: string | null, readonly reference?: string) {
		super(message);
	}
}

export async function ok(res: Response) {
	if (!res.ok) {
		const detail = await res.text().catch(() => '');
		let parsed: unknown, kind: unknown, reference: unknown, wellFormed = false;
		try { ({ detail: parsed, kind, reference } = JSON.parse(detail) ?? {}); wellFormed = true; } catch { /* Non-JSON failures keep the HTTP status below. */ }
		const refusal = docOpenFailure(parsed);
		if (refusal) throw refusal;
		// A JSON body stays whole so readers can parse it; only raw text (an HTML error page) is cut.
		throw new RequestRefused(`${res.status} ${wellFormed ? detail : detail.slice(0, 200)}`, typeof kind === 'string' ? kind : null, typeof reference === 'string' ? reference : undefined);
	}
	return res.json();
}

export interface TreeNode {
	rel: string;
	name: string;
	size: number;
	mtime: number;
	tmp: boolean;
	artifact?: {
		id: string;
		description: string | null;
		owner_thread_id: string;
		owner_thread: string | null;
		updated_at: string;
	};
	owner_name?: string;
	freshness?: Pick<DocumentFreshness, 'state'>;
}
/** A doc root as listed: enough to tell where a path sits, without its files. */
export interface ScopeRoot {
	id: string;
	label: string;
	kind: 'workspace' | 'repo';
	path: string;
}

/** A root with its walked files, as the Files panel lists them. */
export interface TreeRoot extends ScopeRoot {
	nodes: TreeNode[];
	capped: boolean;
}

export async function fetchTree(projectId?: string | null): Promise<TreeRoot[]> {
	const q = projectId ? `?project_id=${encodeURIComponent(projectId)}` : '';
	const data = await ok(await apiFetch(`/api/files/tree${q}`, { sessionInAddress: true }));
	return data.roots;
}

/**
 * The scope's doc roots with no file listing.
 *
 * A link target only resolves against the root paths, so opening a document from
 * chat asks for these and leaves the server walking nothing.
 */
export async function fetchRoots(projectId?: string | null): Promise<ScopeRoot[]> {
	const q = `?nodes=false${projectId ? `&project_id=${encodeURIComponent(projectId)}` : ''}`;
	const data = await ok(await apiFetch(`/api/files/tree${q}`, { sessionInAddress: true }));
	return data.roots;
}

/**
 * Read-only revision probe for an open tab.
 *
 * Never registers the read to a thread and never emits a change notification,
 * so it is safe to call on a change nudge or when the window regains focus.
 * With `within`, the answer and its body must arrive inside that many ms or the
 * probe ends with `PostTimeoutError`.
 */
export async function fetchRevision(
	path: string,
	projectId?: string | null,
	artifactId?: string | null,
	within?: number,
): Promise<DocRevision> {
	const q = `?path=${encodeURIComponent(path)}`
		+ (projectId ? `&project_id=${encodeURIComponent(projectId)}` : '')
		+ (artifactId ? `&artifact_id=${encodeURIComponent(artifactId)}` : '');
	const init = { sessionInAddress: true };
	return within ? readWithin(`/api/files/revision${q}`, init, within, ok) : ok(await apiFetch(`/api/files/revision${q}`, init));
}

export async function fetchContent(path: string, opts: { projectId?: string | null; threadId?: string | null; liveOpen?: boolean } = {}): Promise<DocContent> {
	const q =
		`?path=${encodeURIComponent(path)}` +
		(opts.projectId ? `&project_id=${encodeURIComponent(opts.projectId)}` : '') +
		(opts.threadId ? `&thread_id=${encodeURIComponent(opts.threadId)}` : '') +
		(opts.liveOpen ? '&live_open=true' : '');
	return ok(await apiFetch(`/api/files/content${q}`, { sessionInAddress: true }));
}

export interface DocWriteResult {
	saved: boolean;
	size: number;
	mtime: number;
	revision: string;
	/** The version this save recorded, if it recorded one. */
	version?: string | null;
	artifact?: ArtifactRow | null;
	/** Set when the file saved but its context-change notice could not be
	 * recorded; the save is still complete and the text is shown once. */
	context_notice_error?: string | null;
}

export async function writeContent(path: string, text: string, opts: { projectId?: string | null; threadId?: string | null; create?: boolean; description?: string | null; expectedSha256?: string | null } = {}): Promise<DocWriteResult> {
	return ok(await apiFetch(`/api/files/content`, {
		sessionInAddress: true,
		method: 'PUT',
		headers: { 'Content-Type': 'application/json' },
		// expected_sha256 is the text this tab started from: the save is refused
		// unless the file still holds it, so an outside edit is never overwritten. Null = the
		// plain overwrite this endpoint always did.
		body: JSON.stringify({ path, text, description: opts.description ?? null, project_id: opts.projectId ?? null, thread_id: opts.threadId ?? null, create: opts.create ?? false, expected_sha256: opts.expectedSha256 ?? null })
	}));
}

/** With `within`, the answer and its body come inside that many milliseconds or it fails with `PostTimeoutError`. */
export async function registerArtifact(path: string, opts: { projectId?: string | null; threadId?: string | null; within?: number } = {}): Promise<ArtifactRow> {
	const init = {
		sessionInAddress: true,
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify({ path, project_id: opts.projectId ?? null, thread_id: opts.threadId ?? null })
	};
	const data = opts.within ? await readWithin(`/api/files/register`, init, opts.within, ok) : await ok(await apiFetch(`/api/files/register`, init));
	return data.artifact;
}

export async function patchDescription(artifactId: string, description: string): Promise<ArtifactRow> {
	const data = await ok(await apiFetch(`/api/artifacts/${artifactId}`, {
		sessionInAddress: true,
		method: 'PATCH',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify({ description })
	}));
	return data.artifact;
}

export async function markArtifactVerified(artifactId: string): Promise<ArtifactRow> {
	const response = await apiFetch(`/api/artifacts/${artifactId}/verify`, { sessionInAddress: true, method: 'POST' });
	if (!response.ok) {
		const body = await response.json().catch(() => null);
		throw new Error(typeof body?.detail === 'string' ? body.detail : 'Couldn’t mark this document verified.');
	}
	return (await response.json()).artifact;
}

/** With `within`, the answer and its body come inside that many milliseconds or it fails with `PostTimeoutError`. */
export async function fetchComments(artifactId: string, within?: number): Promise<CommentList> {
	const timing = timingHeaders();
	const init = { sessionInAddress: true, headers: timing.headers };
	const read = (response: Response) => { timing.answered(response); return ok(response); };
	return within ? readWithin(`/api/artifacts/${artifactId}/comments`, init, within, read) : read(await apiFetch(`/api/artifacts/${artifactId}/comments`, init));
}

export async function postComment(
	artifactId: string,
	c: { body: string; parent_id?: string; anchor_text?: string; from_off?: number; to_off?: number; anchor_prefix?: string; anchor_suffix?: string; review?: boolean; author?: string; author_kind?: 'user' | 'agent'; client_id?: string; live_capture?: boolean; region?: ImageRegion; diagram_source?: string; delivery_policy?: 'immediate' | 'document-held'; tagged_agent_ids?: string[]; tagged_agent_mentions?: import('$lib/components/comments/mentionSelection').MentionOccurrence[]; thread_id?: string | null }
): Promise<ServerComment> {
	// The answer and its body share one deadline: a post never waits on either without end.
	const timing = timingHeaders(c.client_id);
	const data = await timed(c.client_id, 'post', () => readWithin(
		`/api/artifacts/${artifactId}/comments`,
		{ sessionInAddress: true, method: 'POST', headers: { 'Content-Type': 'application/json', ...timing.headers }, body: JSON.stringify({ ...c, delivery_policy: c.delivery_policy ?? documentCommentDeliveryPolicy() }) },
		COMMENT_POST_TIMEOUT_MS,
		(response) => { timing.answered(response); noteServerTiming(c.client_id, response.headers.get('server-timing')); return ok(response); }
	));
	return data.comment;
}

export async function patchComment(commentId: string, fields: Partial<{ resolved: boolean; acked: boolean; body: string; from_off: number; to_off: number; anchor_text: string; region: ImageRegion; diagram_source: string }>): Promise<ServerComment> {
	const data = await ok(await apiFetch(`/api/comments/${commentId}`, {
		sessionInAddress: true,
		method: 'PATCH',
		headers: { 'Content-Type': 'application/json' },
		// A reopen queues feedback in the lane the person's preference names, as a new comment does.
		body: JSON.stringify(fields.resolved === false ? { ...fields, delivery_policy: documentCommentDeliveryPolicy() } : fields)
	}));
	return data.comment;
}

export async function dismissCommentAttention(artifactId: string): Promise<void> {
	await ok(await apiFetch(`/api/artifacts/${encodeURIComponent(artifactId)}/comments/dismiss-all`, { method: 'POST' }));
}

export async function markCommentThreadViewed(artifactId: string, rootId: string, seenReplyId: string): Promise<{ root_id: string; new_reply_ids: string[] }> {
	return ok(await apiFetch(`/api/artifacts/${artifactId}/comments/${rootId}/viewed`, {
		method: 'POST', headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify({ seen_reply_id: seenReplyId })
	}));
}

export async function persistPositions(artifactId: string, updates: { id: string; from_off: number; to_off: number }[]) {
	if (!updates.length) return;
	await ok(await apiFetch(`/api/artifacts/${artifactId}/comments/positions`, {
		sessionInAddress: true,
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify({ updates })
	}));
}

export async function linkRepo(projectId: string, path: string) {
	return ok(await apiFetch(`/api/projects/${projectId}/repos`, {
		sessionInAddress: true,
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify({ mode: 'link', path })
	}));
}

/** Hide (quiet) or restore (visible) an artifact registration in one thread's pane. */
export async function setArtifactDisplay(
	artifactId: string,
	threadId: string,
	hidden: boolean
): Promise<ArtifactRow> {
	const data = await ok(await apiFetch(`/api/artifacts/${artifactId}/display`, {
		sessionInAddress: true,
		method: 'PATCH',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify({ thread_id: threadId, hidden })
	}));
	return data.artifact;
}

/**
 * Pin or unpin an artifact in one thread's pane.
 *
 * A pinned artifact is kept when the plan task it was produced under settles,
 * and leads its list -- the top-level pane, or its own worktree group if the
 * file lives in one (pinning does not lift a file out of its group). This is
 * the override for the path-based default: a throwaway note can live in a
 * durable directory, and a durable file that lives in a worktree can be
 * pinned so it survives that worktree's own lifecycle.
 */
export async function setArtifactPinned(
	artifactId: string,
	threadId: string,
	pinned: boolean
): Promise<ArtifactRow> {
	const data = await ok(await apiFetch(`/api/artifacts/${artifactId}/pinned`, {
		sessionInAddress: true,
		method: 'PATCH',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify({ thread_id: threadId, pinned })
	}));
	return data.artifact;
}

/** Read one thread's artifact pane. Read-only: the server repairs after responding. */
export async function fetchArtifactPane(threadId: string, signal?: AbortSignal): Promise<PaneData> {
	return ok(await apiFetch(`/api/threads/${threadId}/artifacts`, { sessionInAddress: true, signal }));
}

export interface ReconcileReceipt {
	id: string;
	artifact_id: string;
	action: string;
	status: 'applied' | 'skipped' | 'failed';
	reason: string | null;
}

export interface ReconcileApplyResult {
	ok: boolean;
	mode: 'apply';
	counts: { applied: number; skipped: number; failed: number };
	receipts: ReconcileReceipt[];
}

/** Idempotently retry known artifact repairs for one thread (explicit apply, not a GET side effect). */
export async function reconcileArtifactsApply(threadId: string): Promise<ReconcileApplyResult> {
	return ok(await apiFetch(`/api/threads/${threadId}/artifacts/reconcile`, {
		sessionInAddress: true,
		method: 'POST'
	}));
}
