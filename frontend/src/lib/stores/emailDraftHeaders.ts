import { get, writable } from 'svelte/store';
import type { EmailDraftInfo, EmailDraftState } from '$lib/emailDraft';

/**
 * The newest email-draft reading the server sent for each loaded document, by artifact id: from the document's load, then
 * from each live frame that carries one. Only the draft record makes a file an email draft, so a document with no entry
 * here opens as an ordinary document.
 */
export const emailDraftHeaders = writable<Record<string, EmailDraftInfo>>({});

/** A load says whether the file is an email draft; a load that says it isn't clears what an earlier one said. */
export function noteDocumentLoad(artifactId: string | null, draft: EmailDraftInfo | null | undefined): void {
	if (!artifactId) return;
	emailDraftHeaders.update((all) => {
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
export function noteActionState(artifactId: string, draftId: string | null, learned: EmailDraftState | null): EmailDraftState {
	const draft = get(emailDraftHeaders)[artifactId];
	if (!draft || (draftId && draft.id !== draftId)) return learned ?? 'open';
	const known = draft.state ?? 'open';
	if (!learned || known === 'sent' || known === 'discarded') return known;
	emailDraftHeaders.update((all) => ({ ...all, [artifactId]: { ...all[artifactId], state: learned } }));
	return learned;
}

/** A live frame's newer reading of the header, for a document its load found to be an email draft. */
export function noteLiveHeader(artifactId: string | undefined, draft: EmailDraftInfo | undefined): void {
	if (!artifactId || !draft) return;
	emailDraftHeaders.update((all) => ({ ...all, [artifactId]: { ...all[artifactId], ...draft } }));
}
