import { get } from 'svelte/store';
import { fetchRevision } from '$lib/api/docs';
import { apiFetch } from '$lib/api/request';
import { openArtifactTab, openDecisionTab, setActiveSurface, setLeafVisible } from '$lib/stores/artifactWorkspace';
import { chatMessageJump } from '$lib/stores/chatReplyJump';
import { openSubagentRequest } from '$lib/stores/subagents';
import { activeThreadId, threads } from '$lib/stores/threads';
import { isMobile } from '$lib/stores/viewport';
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

const threadOf = (item: Point) => (item.private ? item.thread_id : item.source?.thread_id) ?? item.agent_id;

/** The app's open path lands somewhere else when it cannot open, so this asks first and the list stays put. */
export async function blocked(item: Point): Promise<Failure | null> {
	const thread = threadOf(item);
	try {
		const chat = await apiFetch(`/api/delegation/threads/${encodeURIComponent(thread)}/status?messages=0`, { sessionInAddress: true });
		if (chat.status === 404) return 'chat';
		if (!chat.ok) return 'unreachable';
		const doc = item.private || item.source?.kind !== 'doc_comment' ? null : item.source;
		if (!doc?.path) return null;
		// The viewer's own check, so a document it would show as unavailable is caught here.
		const project = get(threads).find((row) => row.id === thread)?.project_id;
		return (await fetchRevision(doc.path, project, doc.artifact_id ?? undefined)).exists ? null : 'document';
	} catch {
		return 'unreachable';
	}
}

/** Opens the chat, document or decision a point was made in. Rejects when the app could not open it. */
export async function openWhereMade(item: Point): Promise<void> {
	const thread = threadOf(item);
	await new Promise<void>((resolve, reject) => openSubagentRequest.set({ threadId: thread, onOpened: resolve, onError: reject }));
	const source = item.private ? undefined : item.source;
	if (source?.kind === 'doc_comment' && source.path) {
		const landing = source.comment_id ? { landOn: 'new-replies' as const, landOnCommentId: source.comment_id } : {};
		openArtifactTab(thread, { artifactId: source.artifact_id, path: source.path, title: source.title ?? source.path.split('/').pop() ?? source.path, ...landing });
	} else if (source?.kind === 'decision_answer' && source.external_id) {
		openDecisionTab(thread, { externalId: source.external_id, title: source.title ?? 'Decision' });
	} else {
		// A phone draws the chat's last open document over it, which would hide a correction made in chat.
		if (get(isMobile)) { setLeafVisible(thread, false); setActiveSurface(thread, 'chat'); }
		// The chat goes to the message and marks it. A worker's chat opens beside its parent's, which has no such landing.
		if (source?.message_id && typeof source.seq === 'number' && get(activeThreadId) === thread) chatMessageJump.set({ threadId: thread, messageId: source.message_id, seq: source.seq });
	}
}
