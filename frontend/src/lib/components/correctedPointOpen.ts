import { get } from 'svelte/store';
import { fetchRevision, fetchRoots, ok } from '$lib/api/docs';
import { referenceFrom } from '$lib/api/errorReference';
import { apiFetch } from '$lib/api/request';
import { findDocument } from '$lib/findDocument';
import { focusPlanNode } from '$lib/planNodeFocus';
import { openArtifactTab, openDecisionTab, setActiveSurface, setLeafVisible } from '$lib/stores/artifactWorkspace';
import { chatMessageJump } from '$lib/stores/chatReplyJump';
import { openSubagentRequest, resolveSubagentOpenTarget, subagentMeta } from '$lib/stores/subagents';
import { activeThreadId } from '$lib/stores/threads';
import { uiScope } from '$lib/stores/uiScope';
import { isMobile } from '$lib/stores/viewport';
import { referenceOf } from './correctedMistakesRead';
import type { Opens, Point } from './correctedPoints';

/** `chat` and `document`: what it was made on is gone, and the server stops listing it once it knows. */
export type Gone = 'chat' | 'document';
/** `task`: the chat whose plan held it is gone. `file`: the file is gone. */
export type Failure = 'unreachable' | Gone | 'task' | 'file';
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
	task: 'The chat that task was in was deleted. Its link leaves this list when it next loads.',
	file: 'That file was moved or deleted. Ask this agent where it is.',
};

const threadOf = (item: Point) => item.source?.thread_id ?? item.agent_id;

type Doc = { path: string; title: string | null; artifactId?: string | null };
/** What stops the press and the server's reference for it, or nothing and the document to open when it was made on one. */
export type Found = { why: Failure; reference?: string; document?: undefined } | { why: null; document?: Doc };

/** What the server says of one chat. Asked of it, because the app's own list of chats holds no subagent's. */
type Chat = { project_id?: string | null; thread_kind?: string; parent_thread_id?: string | null };
const statusOf = (thread: string) => apiFetch(`/api/delegation/threads/${encodeURIComponent(thread)}/status?messages=0`, { sessionInAddress: true });

/** The project documents are read under once goTo() is done: that of the chat it selects, which for a subagent is its parent. Selecting a parent that is a subagent too leaves the project on screen as it is. */
async function projectShown(chat: Chat): Promise<string | null | undefined> {
	if (chat.thread_kind !== 'subagent' || !chat.parent_thread_id) return chat.project_id;
	const parent = await ok(await statusOf(chat.parent_thread_id)) as Chat;
	return parent.thread_kind === 'subagent' ? get(uiScope)?.id : parent.project_id;
}

/** The instruction file, which the server names from the workspace's own folder whatever project the chat is in. */
async function findFile(path: string, project: string | null | undefined): Promise<Found> {
	const workspace = path.startsWith('/') ? null : (await fetchRoots(null)).find((root) => root.kind === 'workspace');
	if (workspace === undefined) return { why: 'unreachable' };
	const full = workspace ? `${workspace.path}/${path}` : path;
	const found = await fetchRevision(full, project);
	return found.exists ? { why: null, document: { path: found.path ?? full, title: null, artifactId: found.artifact_id } } : { why: 'file' };
}

/** The app's open path lands somewhere else when it cannot open, so this asks first and the list stays put. `opens`: a name under the point; without it, where the point was made. */
export async function find(item: Point, opens?: Opens): Promise<Found> {
	const thread = opens?.kind === 'task' ? opens.thread : threadOf(item);
	try {
		const answer = await statusOf(thread);
		if (answer.status === 404) return { why: opens?.kind === 'task' ? 'task' : 'chat' };
		if (!answer.ok) return { why: 'unreachable', reference: await referenceFrom(answer) };
		const chat = await answer.json() as Chat;
		if (opens) return opens.kind === 'file' ? await findFile(opens.path, await projectShown(chat)) : { why: null };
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
		return (await fetchRevision(document.path, await projectShown(chat), source.artifact_id ?? undefined)).exists ? { why: null, document } : { why: 'document' };
	} catch (problem) {
		return { why: 'unreachable', reference: referenceOf(problem) };
	}
}

const nameOf = (document: Doc) => document.title ?? document.path.split('/').pop() ?? document.path;
const goTo = (thread: string) => new Promise<void>((resolve, reject) => openSubagentRequest.set({ threadId: thread, onOpened: resolve, onError: reject }));
/** The chat whose tabs are on screen once goTo() is done. A subagent's chat is itself a tab beside its parent's, so a document opened with it goes there too. */
const tabsOf = (thread: string) => resolveSubagentOpenTarget(thread, get(subagentMeta))?.parentThreadId ?? thread;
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
		openArtifactTab(tabsOf(thread), { artifactId: document.artifactId, path: document.path, title: nameOf(document) });
	} else if (source?.kind === 'doc_comment' && document) {
		const landing = source.comment_id ? { landOn: 'new-replies' as const, landOnCommentId: source.comment_id } : {};
		openArtifactTab(tabsOf(thread), { artifactId: source.artifact_id, path: document.path, title: nameOf(document), ...landing });
	} else if (source?.kind === 'decision_answer' && source.external_id) {
		openDecisionTab(tabsOf(thread), { externalId: source.external_id, title: source.title ?? 'Decision' });
	} else {
		uncoverChat(thread);
		// The chat goes to the message and marks it. A worker's chat opens beside its parent's, which has no such landing.
		if (source?.message_id && typeof source.seq === 'number' && get(activeThreadId) === thread) chatMessageJump.set({ threadId: thread, messageId: source.message_id, seq: source.seq });
	}
}
