import { get } from 'svelte/store';
import { failureReference } from '$lib/api/errorBody';
import { apiFetch } from '$lib/api/request';
import { chatCommentDrafts } from '$lib/chatCommentDrafts.svelte';
import { adoptCommentThreads, newReplyQuotes } from '$lib/chatCommentRefresh';
import { itemRows, type CommentRow } from '$lib/commentSource';
import { oneAtATime } from '$lib/oneAtATime';
import { chatDraftOf, keptCommentDrafts } from '$lib/stores/keptCommentDrafts.svelte';
import { on } from '$lib/ws/events';
import { watchThread } from '$lib/ws/send';

/** How many open panes show each item: the same one can be open in two. */
const shown = new Map<string, number>();
const rowOf = (item: string): CommentRow | undefined => get(itemRows).find((row) => row.id === item);
const threadsOf = (item: string) => rowOf(item)?.chat_comments ?? [];

/** Whether a comment on this item, or a person's reply in one of its threads, is still waiting to go to its agent. */
const hasQueued = (item: string): boolean => threadsOf(item).some((comment) => comment.delivery_state === 'queued'
	|| comment.answers.some((answer) => answer.author_kind === 'user' && answer.delivery_state === 'queued'));

/** Why the last read of an item's threads failed: the server's reference for it, when it gave one. */
export type ThreadsFailure = { reference?: string };

/**
 * Keeps an open item's comment threads while a pane shows it. They are read on opening, on reconnecting, and when a notice
 * names the item: a comment on it posted or delivered, or answered. A hold put on a queued comment sends no notice, so
 * while one is queued they are also read when its agent's turn ends. It follows that agent's chat meanwhile, which is
 * where delivery is reported. A failed read leaves the threads on screen as they are.
 */
export function showItemThreads(item: string, threadId: string, { onFailure, onReply }: {
	/** The last read's failure, or null once one succeeds. */
	onFailure: (failure: ThreadsFailure | null) => void;
	/** An agent's new answer landed on these words; not one that was there on the first read. */
	onReply: (quote: string) => void;
}): { read: () => void; stop: () => void } {
	shown.set(item, (shown.get(item) ?? 0) + 1);
	if (shown.get(item) === 1) itemRows.update((rows) => [...rows, { id: item, item, thread_id: threadId, chat_comments: [] }]);
	let opened = false;
	const reads = oneAtATime(async (signal) => {
		let reference: string | undefined;
		try {
			const response = await apiFetch(`/api/threads/${encodeURIComponent(threadId)}/chat-comment-threads`, {
				method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ message_ids: [item] }), signal,
			});
			if (!response.ok) { reference = await failureReference(response); throw new Error(`HTTP ${response.status}`); }
			const { messages } = await response.json();
			if (signal.aborted) return;
			if (opened) for (const quote of newReplyQuotes(threadsOf(item), messages)) onReply(quote);
			opened = true;
			adoptCommentThreads(threadId, messages);
			onFailure(null);
		} catch (error) {
			if (signal.aborted) return;
			console.error('Could not read the comment threads on this item', error);
			onFailure({ reference });
		}
	});
	const read = () => void reads.run();
	read();
	const stops = [
		on('chat_comments_changed', (frame: { thread_id?: string; target_items?: string[] }) => {
			if (frame?.thread_id === threadId && frame.target_items?.includes(item)) read();
		}),
		on('turn_complete', (frame: { thread_id?: string }) => { if (frame?.thread_id === threadId && hasQueued(item)) read(); }),
		on('connected', read),
		watchThread(threadId),
	];
	return { read, stop: () => {
		reads.cancel();
		for (const stop of stops) stop();
		const left = (shown.get(item) ?? 1) - 1;
		if (left) shown.set(item, left); else shown.delete(item);
		// Another pane still showing it paints again, since the one closing cleared what both had recorded.
		itemRows.update((rows) => (left ? [...rows] : rows.filter((row) => row.id !== item)));
	} };
}

/** Whether the person has written a comment on this item, or a reply in one of its threads, that has not been sent. */
export function hasUnsentComment(item: string): boolean {
	const comment = keptCommentDrafts.keys().some((key) => chatDraftOf(key)?.messageId === item && !!keptCommentDrafts.get(key)?.body.trim());
	return comment || threadsOf(item).some(({ id }) => !!chatCommentDrafts.get(id).trim());
}
