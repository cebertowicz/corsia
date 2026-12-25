import { get } from 'svelte/store';
import { apiFetch } from '$lib/api/request';
import { chatCommentDrafts } from '$lib/chatCommentDrafts.svelte';
import { adoptCommentThreads } from '$lib/chatCommentRefresh';
import { itemRows } from '$lib/commentSource';
import { chatDraftOf, keptCommentDrafts } from '$lib/stores/keptCommentDrafts.svelte';
import { on } from '$lib/ws/events';
import { watchThread } from '$lib/ws/send';

/** How many open panes show each item: the same one can be open in two. */
const shown = new Map<string, number>();

/**
 * Keeps an open item's comment threads while a pane shows it, and returns what lets go. They are read on opening and
 * whenever one may have changed: a comment on it posted or delivered, or its agent's update or finished turn, which can
 * carry an answer. It follows that agent's chat meanwhile, which is where delivery is reported.
 */
export function showItemThreads(item: string, threadId: string): () => void {
	shown.set(item, (shown.get(item) ?? 0) + 1);
	if (shown.get(item) === 1) itemRows.update((rows) => [...rows, { id: item, item, thread_id: threadId, chat_comments: [] }]);
	let latest = 0;
	async function read(): Promise<void> {
		const mine = ++latest;
		try {
			const response = await apiFetch(`/api/threads/${encodeURIComponent(threadId)}/chat-comment-threads`, {
				method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ message_ids: [item] }),
			});
			if (!response.ok) throw new Error(`HTTP ${response.status}`);
			const { messages } = await response.json();
			if (mine === latest) adoptCommentThreads(threadId, messages);
		} catch (error) { console.error('Could not read the comment threads on this item', error); }
	}
	void read();
	const stops = [
		on('chat_comments_changed', (frame: { thread_id?: string; target_items?: string[] }) => {
			if (frame?.thread_id === threadId && frame.target_items?.includes(item)) void read();
		}),
		on('turn_complete', (frame: { thread_id?: string }) => { if (frame?.thread_id === threadId) void read(); }),
		on('thread_updates_changed', (frame: { thread_ids?: string[] }) => { if (frame?.thread_ids?.includes(threadId)) void read(); }),
		on('connected', () => void read()),
		watchThread(threadId),
	];
	return () => {
		latest += 1;
		for (const stop of stops) stop();
		const left = (shown.get(item) ?? 1) - 1;
		if (left) shown.set(item, left); else shown.delete(item);
		// Another pane still showing it paints again, since the one closing cleared what both had recorded.
		itemRows.update((rows) => (left ? [...rows] : rows.filter((row) => row.id !== item)));
	};
}

/** Whether the person has written a comment on this item, or a reply in one of its threads, that has not been sent. */
export function hasUnsentComment(item: string): boolean {
	const comment = keptCommentDrafts.keys().some((key) => chatDraftOf(key)?.messageId === item && !!keptCommentDrafts.get(key)?.body.trim());
	return comment || (get(itemRows).find((row) => row.id === item)?.chat_comments ?? []).some(({ id }) => !!chatCommentDrafts.get(id).trim());
}
