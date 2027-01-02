import { get, writable } from 'svelte/store';
import type { EmailDraftInfo, EmailDraftState } from '$lib/emailDraft';

/**
 * The newest email-draft reading the server sent for each loaded document, by artifact id: from the document's load, then
 * from each live frame that carries one. Only the draft record makes a file an email draft, so a document with no entry
 * here opens as an ordinary document.
 */
export const emailDraftHeaders = writable<Record<string, EmailDraftInfo>>({});

const isFinal = (state: EmailDraftState | undefined) => state === 'sent' || state === 'discarded';

/**
 * A load says whether the file is an email draft; a load that says it isn't clears what an earlier one said. How a draft
 * ended is final on the server, so a load that read it before then doesn't undo it.
 */
export function noteDocumentLoad(artifactId: string | null, draft: EmailDraftInfo | null | undefined): void {
	if (!artifactId) return;
	emailDraftHeaders.update((all) => {
		const known = all[artifactId];
		if (draft && known?.id === draft.id && isFinal(known.state)) return { ...all, [artifactId]: { ...known, ...draft, state: known.state } };
		if (draft) return { ...all, [artifactId]: draft };
		if (!(artifactId in all)) return all;
		const rest = { ...all };
		delete rest[artifactId];
		return rest;
	});
}

/**
 * What an action learned about its draft (null: nothing), and the state the draft then has. Sent and not to send are
 * final on the server, so once either is known here, a late answer to an earlier press, or none at all, can't undo it.
 */
export function noteActionState(artifactId: string, draftId: string | null, learned: EmailDraftState | null, notDeliveredTo: string[] = []): EmailDraftState {
	const draft = get(emailDraftHeaders)[artifactId];
	if (!draft || (draftId && draft.id !== draftId)) return learned ?? 'open';
	const known = draft.state ?? 'open';
	if (notDeliveredTo.length) emailDraftHeaders.update((all) => ({ ...all, [artifactId]: { ...all[artifactId], notDeliveredTo } }));
	if (!learned || isFinal(known)) return known;
	emailDraftHeaders.update((all) => ({ ...all, [artifactId]: { ...all[artifactId], state: learned } }));
	return learned;
}

/**
 * The drafts whose send was pressed on this page and hasn't ended, by artifact id. The server's state alone can't say it:
 * a draft reads as sending both while its send runs and after one that couldn't be confirmed.
 */
export const sendsUnderWay = writable<ReadonlySet<string>>(new Set());

/** Runs a send, and keeps its draft in `sendsUnderWay` until the send has ended, however it ends. */
export async function whileSending(artifactId: string, send: () => Promise<void>): Promise<void> {
	sendsUnderWay.update((all) => new Set(all).add(artifactId));
	try { await send(); } finally { sendsUnderWay.update((all) => new Set([...all].filter((id) => id !== artifactId))); }
}

/** Runs `then` once, when no send of this draft is under way on this page: at once if none is. */
export function whenSendEnds(artifactId: string, then: () => void): void {
	if (!get(sendsUnderWay).has(artifactId)) { then(); return; }
	const stop = sendsUnderWay.subscribe((all) => { if (!all.has(artifactId)) { stop(); then(); } });
}

/** A live frame's newer reading of the header, for a document its load found to be an email draft. */
export function noteLiveHeader(artifactId: string | undefined, draft: EmailDraftInfo | undefined): void {
	if (!artifactId || !draft) return;
	emailDraftHeaders.update((all) => ({ ...all, [artifactId]: { ...all[artifactId], ...draft } }));
}
