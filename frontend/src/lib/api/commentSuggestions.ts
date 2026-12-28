import type { ServerComment } from './docs';
import { apiFetch } from './request';

export interface SuggestionDecision {
	comment?: ServerComment;
	accepted?: string[];
	decision_event_id?: string;
	skipped?: { id: string; reason: string }[];
	text?: string;
	revision?: string;
	/** The version this write recorded, if it recorded one. */
	version?: string | null;
}

/** The server's kind for an accept whose text stayed in the document while its acceptance went unrecorded. */
export const ACCEPT_UNRECORDED_KEPT = 'unrecorded_kept';

/**
 * The server answered and turned the decision down. A request that never got an answer throws fetch's own error instead.
 * `kind` is the server's reason (`stale`, `decided`, `unrecorded`, …); several share one status, so it is what to act on.
 * `reference` is the short error reference its log line carries, and `landed` the suggestions whose accepted text
 * stayed in the document, on an `unrecorded_kept` refusal.
 */
export class SuggestionRefused extends Error {
	constructor(
		message: string, readonly status: number, readonly kind: string | null = null,
		readonly reference: string | null = null, readonly landed: string[] = [],
	) {
		super(message);
	}
}

/** This side stopped before asking the server (the document could not be saved first); its message is a sentence written for the person. */
export class SuggestionBlocked extends Error {}

export async function decideSuggestion(
	commentId: string, decision: 'accept' | 'reject', allFromAuthor = false
): Promise<SuggestionDecision> {
	const response = await apiFetch(`/api/comments/${commentId}/decision`, {
		sessionInAddress: true,
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify({ decision, all_from_author: allFromAuthor }),
	});
	return decided(response, allFromAuthor ? 'Couldn’t accept the suggestions. Try again.' : `Couldn’t ${decision} this suggestion. Try again.`);
}

/** Accept every open suggestion on a document, from every author, in one write; having none is not an error. */
export async function acceptAllSuggestions(artifactId: string): Promise<SuggestionDecision> {
	const response = await apiFetch(`/api/artifacts/${encodeURIComponent(artifactId)}/suggestions/accept-all`, { sessionInAddress: true, method: 'POST' });
	return decided(response, 'Couldn’t accept the suggestions. Try again.');
}

export async function transitionSuggestionHistory(
	artifactId: string, eventId: string, ids: string[], direction: 'undo' | 'redo', expectedSha256: string, text: string
): Promise<SuggestionDecision> {
	const response = await apiFetch(`/api/artifacts/${encodeURIComponent(artifactId)}/suggestions/history`, {
		sessionInAddress: true,
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify({ event_id: eventId, ids, direction, expected_sha256: expectedSha256, text }),
	});
	return decided(response, 'Couldn’t change the suggestion. Reload and try again.');
}

async function decided(response: Response, fallback: string): Promise<SuggestionDecision> {
	if (!response.ok) {
		let detail = fallback, kind: string | null = null, reference: string | null = null;
		let landed: string[] = [];
		try {
			const body = await response.json();
			if (typeof body.detail === 'string') detail = body.detail;
			else if (body.detail && typeof body.detail.line === 'string') detail = body.detail.line;
			if (typeof body.kind === 'string') kind = body.kind;
			if (typeof body.reference === 'string') reference = body.reference;
			if (Array.isArray(body.landed) && body.landed.every((id: unknown) => typeof id === 'string')) landed = body.landed;
		} catch { /* Preserve the useful local fallback for non-JSON errors. */ }
		throw new SuggestionRefused(detail, response.status, kind, reference, landed);
	}
	return response.json();
}
