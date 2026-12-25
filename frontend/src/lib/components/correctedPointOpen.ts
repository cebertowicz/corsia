import { get } from 'svelte/store';
import { fetchRevision, fetchRoots } from '$lib/api/docs';
import { referenceFrom } from '$lib/api/errorReference';
import { apiFetch } from '$lib/api/request';
import { findDocument } from '$lib/findDocument';
import { isScopeRefusal } from '$lib/linkedFile';
import { focusPlanNode } from '$lib/planNodeFocus';
import { openArtifactTab, openDecisionTab, setActiveSurface, setLeafVisible } from '$lib/stores/artifactWorkspace';
import { chatMessageJump } from '$lib/stores/chatReplyJump';
import { openSubagentRequest } from '$lib/stores/subagents';
import { activeThreadId, threads } from '$lib/stores/threads';
import { isMobile } from '$lib/stores/viewport';
import { referenceOf } from './correctedMistakesRead';
import type { Opens, Point } from './correctedPoints';

/** `chat` and `document`: what it was made on is gone, and the server stops listing it once it knows. */
export type Gone = 'chat' | 'document';
/** `task`: the chat whose plan held it is gone. `file`, `outside`: the file is gone, or this agent's chat may not show it. */
export type Failure = 'unreachable' | Gone | 'task' | 'file' | 'outside';
export const isGone = (why: Failure): why is Gone => why === 'chat' || why === 'document';
/** Said once its row has left the list. */
export const LEFT: Record<Gone, string> = {
	chat: 'That chat was deleted, so its corrections are no longer listed.',
	document: 'That document was deleted, so its corrections are no longer listed.',
};
/** Said on the row. `chat` and `document` are for one the server still lists: it has not checked the file yet, or could not be read again. */
export const FAILED: Record<Failure, string> = {
	unreachable: 'Couldn’t open it. Try again.',
	chat: 'That chat was deleted. Its corrections leave this list when it next loads.',
	document: 'That document’s file is missing. If it stays missing, its corrections leave this list.',
	task: 'The chat that task was in was deleted.',
	file: 'That file was moved or deleted.',
	outside: 'That file can’t be opened from this agent’s chat.',
};

const threadOf = (item: Point) => item.source?.thread_id ?? item.agent_id;

type Doc = { path: string; title: string | null; artifactId?: string | null };
/** What stops the press and the server's reference for it, or nothing and the document to open when it was made on one. */
export type Found = { why: Failure; reference?: string; document?: undefined } | { why: null; document?: Doc };

const projectOf = (thread: string) => get(threads).find((row) => row.id === thread)?.project_id;

/** The instruction file, which the server names from the workspace's own folder whatever project the chat is in. */
async function findFile(path: string, thread: string): Promise<Found> {
	const workspace = path.startsWith('/') ? null : (await fetchRoots(null)).find((root) => root.kind === 'workspace');
	if (workspace === undefined) return { why: 'unreachable' };
	const full = workspace ? `${workspace.path}/${path}` : path;
	try {
		const found = await fetchRevision(full, projectOf(thread));
		return found.exists ? { why: null, document: { path: found.path ?? full, title: null, artifactId: found.artifact_id } } : { why: 'file' };
	} catch (problem) {
		if (isScopeRefusal(problem)) return { why: 'outside' };
		throw problem;
	}
}

/** The app's open path lands somewhere else when it cannot open, so this asks first and the list stays put. `opens`: a name under the point; without it, where the point was made. */
export async function find(item: Point, opens?: Opens): Promise<Found> {
	const thread = opens?.kind === 'task' ? opens.thread : threadOf(item);
	try {
		const chat = await apiFetch(`/api/delegation/threads/${encodeURIComponent(thread)}/status?messages=0`, { sessionInAddress: true });
		if (chat.status === 404) return { why: opens?.kind === 'task' ? 'task' : 'chat' };
		if (!chat.ok) return { why: 'unreachable', reference: await referenceFrom(chat) };
		if (opens) return opens.kind === 'file' ? await findFile(opens.path, thread) : { why: null };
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
		return (await fetchRevision(document.path, projectOf(thread), source.artifact_id ?? undefined)).exists ? { why: null, document } : { why: 'document' };
	} catch (problem) {
		return { why: 'unreachable', reference: referenceOf(problem) };
	}
}

const nameOf = (document: Doc) => document.title ?? document.path.split('/').pop() ?? document.path;
const goTo = (thread: string) => new Promise<void>((resolve, reject) => openSubagentRequest.set({ threadId: thread, onOpened: resolve, onError: reject }));
/** A phone draws the chat's last open document over it, which would hide what was asked for in the chat or its plan. */
function uncoverChat(thread: string) {
	if (get(isMobile)) { setLeafVisible(thread, false); setActiveSurface(thread, 'chat'); }
}

/** Opens what find() found: a name under the point, or the chat, document or decision the point was made in. Rejects when the app could not open it. */
export async function openFound(item: Point, opens?: Opens, document?: Doc): Promise<void> {
	if (opens?.kind === 'task') {
		await goTo(opens.thread);
		uncoverChat(opens.thread);
		return focusPlanNode(opens.thread, opens.node, opens.step);
	}
	const thread = threadOf(item);
	await goTo(thread);
	const source = item.source;
	if (opens && document) {
		openArtifactTab(thread, { artifactId: document.artifactId, path: document.path, title: nameOf(document) });
	} else if (source?.kind === 'doc_comment' && document) {
		const landing = source.comment_id ? { landOn: 'new-replies' as const, landOnCommentId: source.comment_id } : {};
		openArtifactTab(thread, { artifactId: source.artifact_id, path: document.path, title: nameOf(document), ...landing });
	} else if (source?.kind === 'decision_answer' && source.external_id) {
		openDecisionTab(thread, { externalId: source.external_id, title: source.title ?? 'Decision' });
	} else {
		uncoverChat(thread);
		// The chat goes to the message and marks it. A worker's chat opens beside its parent's, which has no such landing.
		if (source?.message_id && typeof source.seq === 'number' && get(activeThreadId) === thread) chatMessageJump.set({ threadId: thread, messageId: source.message_id, seq: source.seq });
	}
}
