<script lang="ts">
	import { onDestroy, untrack, type Snippet } from 'svelte';
	import { get, readable } from 'svelte/store';
	import { itemComments, itemRows, provideComments } from '$lib/commentSource';
	import type { SendableChatComment } from '$lib/chatCommentAnchors';
	import { updateRestarting } from '$lib/update/store';
	import ChatCommentSelection from '$lib/components/ChatCommentSelection.svelte';
	import ChatCommentThreads from '$lib/components/ChatCommentThreads.svelte';
	import ChatMarginColumn from '$lib/components/ChatMarginColumn.svelte';
	import { createChatCommentMargin } from '$lib/components/chatCommentMargin.svelte';
	import ReplyAnnouncements from '$lib/components/ReplyAnnouncements.svelte';
	import { Button } from '$lib/components/ui';
	import ErrorReference from '$lib/components/ui/ErrorReference.svelte';
	import { chatCommentPlacement } from '$lib/components/chatCommentPlacement.svelte';
	import { postChatComment } from '$lib/components/composerSend';
	import { showItemThreads, type ThreadsFailure } from './itemThreads';

	/**
	 * A task's or a decision's own words, which the person comments on as they do on a chat message: the same button, box
	 * and thread, sent to the agent the item names. An item that names no agent's chat shows its words alone. Mount it
	 * once for each item: which item it is never changes.
	 */
	let { item, threadId, onScreen = true, onRead, children }: {
		/** The item's Activity key. */
		item: string;
		/** The chat of the agent it came from. */
		threadId: string | null;
		/** Whether the words can be seen: a box or thread never opens for an item a phone keeps behind its list. */
		onScreen?: boolean;
		/** An answer on it was read, so the list's counts are stale. */
		onRead: () => Promise<void> | void;
		children: Snippet;
	} = $props();

	const [key, chat] = untrack(() => [item, threadId]);
	let row = $state<HTMLElement>();
	let failure = $state.raw<ThreadsFailure | null>(null);
	let announcements = $state<ReplyAnnouncements>();
	let readThreads = () => {};
	const scroller = () => row?.closest<HTMLElement>('[data-notice-scroll]') ?? null;
	let margin = $state.raw<ReturnType<typeof createChatCommentMargin> | null>(null);
	if (chat) {
		const source = provideComments(itemComments({ item: key, root: scroller, onRead: () => onRead() }));
		margin = createChatCommentMargin(scroller, () => false, source, readable(chat));
		const threads = showItemThreads(key, chat, { onFailure: (found) => { failure = found; }, onReply: (quote) => announcements?.announce(quote) });
		readThreads = threads.read;
		onDestroy(threads.stop);
	}
	const unplaced = $derived(chatCommentPlacement.unplacedIds(key));
	const detached = $derived(($itemRows.find((entry) => entry.id === key)?.chat_comments ?? []).filter((comment) => unplaced.includes(comment.id)));
	const send = (reply: SendableChatComment) => postChatComment(reply, chat, get(updateRestarting), true);
</script>

{#if chat}
	<div data-comment-row data-message-id={key} bind:this={row}>
		<div data-comment-body>{@render children()}</div>
		{#if detached.length}<ChatCommentThreads messageId={key} threadId={chat} comments={detached} detached />{/if}
		{#if failure}<div class="threads-failed" role="status"><div>Couldn’t load comments. Check the connection and retry.<ErrorReference reference={failure.reference} /></div><Button size="sm" onclick={() => readThreads()}>Retry</Button></div>{/if}
	</div>
	<ReplyAnnouncements bind:this={announcements} />
	{#if margin?.shown}<ChatMarginColumn threadId={chat} scroller={scroller()} selectedId={margin.selectedId} onSelect={(id) => { if (margin) margin.selectedId = id; }} onSendReply={send} composer={margin.composer} />{/if}
	{#if margin && onScreen}<ChatCommentSelection threadId={chat} onSendReply={send} marginComments={margin.shown} bind:selectedCommentId={margin.selectedId} bind:marginComposer={margin.composer} />{/if}
{:else}
	{@render children()}
{/if}

<style>
	/* As a document says it: Retry on its own row under the sentence, so it never touches the end of a wrapped line. */
	.threads-failed { display: flex; flex-direction: column; align-items: flex-start; gap: var(--space-2); margin: var(--space-3) 0 0; color: var(--text-secondary); font-size: var(--text-footnote); }
</style>
