import { get } from 'svelte/store';
import { fetchRevision } from '$lib/api/docs';
import { referenceFrom } from '$lib/api/errorReference';
import { apiFetch } from '$lib/api/request';
import { findDocument } from '$lib/findDocument';
import { openArtifactTab, openDecisionTab, setActiveSurface, setLeafVisible } from '$lib/stores/artifactWorkspace';
import { chatMessageJump } from '$lib/stores/chatReplyJump';
import { openSubagentRequest } from '$lib/stores/subagents';
import { activeThreadId, threads } from '$lib/stores/threads';
import { isMobile } from '$lib/stores/viewport';
import { referenceOf } from './correctedMistakesRead';
import type { Point } from './correctedPoints';

/** `chat` and `document`: what it was made on is gone, and the server stops listing it once it knows. */
export type Gone = 'chat' | 'document';
export type Failure = 'unreachable' | Gone;
/** Said once its row has left the list. */
export const LEFT: Record<Gone, string> = {
	chat: 'That chat was deleted, so its corrections are no longer listed.',
	document: 'That document was deleted, so its corrections are no longer listed.',
};
/** Said on the row. The last two are for one the server still lists: it has not checked the file yet, or could not be read again. */
export const FAILED: Record<Failure, string> = {
	unreachable: 'Couldn’t open it. Try again.',
	chat: 'That chat was deleted. Its corrections leave this list when it next loads.',
	document: 'That document’s file is missing. If it stays missing, its corrections leave this list.',
};

const threadOf = (item: Point) => item.source?.thread_id ?? item.agent_id;

type Doc = { path: string; title: string | null };
/** What stops the press and the server's reference for it, or nothing and the document to open when it was made on one. */
export type Found = { why: Failure; reference?: string; document?: undefined } | { why: null; document?: Doc };

/** The app's open path lands somewhere else when it cannot open, so this asks first and the list stays put. */
export async function find(item: Point): Promise<Found> {
	const thread = threadOf(item);
	try {
		const chat = await apiFetch(`/api/delegation/threads/${encodeURIComponent(thread)}/status?messages=0`, { sessionInAddress: true });
		if (chat.status === 404) return { why: 'chat' };
		if (!chat.ok) return { why: 'unreachable', reference: await referenceFrom(chat) };
		const source = item.source;
		if (source?.kind !== 'doc_comment') return { why: null };
		let document: Doc | null = source.path ? { path: source.path, title: source.title ?? null } : null;
		if (!document && source.artifact_id) {
			// A private row says nothing of its document but the id, so its path is asked for on the press and only the tab gets it.
			const found = await findDocument(source.artifact_id);
			if (found.status === 'missing') return { why: 'document' };
			if (found.status === 'failed') return { why: 'unreachable', reference: found.reference };
			document = { path: found.path, title: found.title };
		}
		if (!document) return { why: null };
		// The viewer's own check, so a document it would show as unavailable is caught here.
		const project = get(threads).find((row) => row.id === thread)?.project_id;
		return (await fetchRevision(document.path, project, source.artifact_id ?? undefined)).exists ? { why: null, document } : { why: 'document' };
	} catch (problem) {
		return { why: 'unreachable', reference: referenceOf(problem) };
	}
}

/** Opens the chat, document or decision a point was made in. Rejects when the app could not open it. */
export async function openWhereMade(item: Point, document?: Doc): Promise<void> {
	const thread = threadOf(item);
	await new Promise<void>((resolve, reject) => openSubagentRequest.set({ threadId: thread, onOpened: resolve, onError: reject }));
	const source = item.source;
	if (source?.kind === 'doc_comment' && document) {
		const landing = source.comment_id ? { landOn: 'new-replies' as const, landOnCommentId: source.comment_id } : {};
		openArtifactTab(thread, { artifactId: source.artifact_id, path: document.path, title: document.title ?? document.path.split('/').pop() ?? document.path, ...landing });
	} else if (source?.kind === 'decision_answer' && source.external_id) {
		openDecisionTab(thread, { externalId: source.external_id, title: source.title ?? 'Decision' });
	} else {
		// A phone draws the chat's last open document over it, which would hide a correction made in chat.
		if (get(isMobile)) { setLeafVisible(thread, false); setActiveSurface(thread, 'chat'); }
		// The chat goes to the message and marks it. A worker's chat opens beside its parent's, which has no such landing.
		if (source?.message_id && typeof source.seq === 'number' && get(activeThreadId) === thread) chatMessageJump.set({ threadId: thread, messageId: source.message_id, seq: source.seq });
	}
}
