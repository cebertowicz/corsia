<script lang="ts">
	import { onDestroy, untrack, type Snippet } from 'svelte';
	import { get } from 'svelte/store';
	import { itemComments, itemRows, provideComments } from '$lib/commentSource';
	import type { SendableChatComment } from '$lib/chatCommentAnchors';
	import { updateRestarting } from '$lib/update/store';
	import ChatCommentSelection from '$lib/components/ChatCommentSelection.svelte';
	import ChatCommentThreads from '$lib/components/ChatCommentThreads.svelte';
	import { chatCommentPlacement } from '$lib/components/chatCommentPlacement.svelte';
	import { postChatComment } from '$lib/components/composerSend';
	import { showItemThreads } from './itemThreads';

	/**
	 * A task's or a decision's own words, which the person comments on as they do on a chat message: the same button, box
	 * and thread, sent to the agent the item names. An item that names no agent's chat shows its words alone. Mount it
	 * once for each item: which item it is never changes.
	 */
	let { item, threadId, onRead, children }: {
		/** The item's Activity key. */
		item: string;
		/** The chat of the agent it came from. */
		threadId: string | null;
		/** An answer on it was read, so the list's counts are stale. */
		onRead: () => Promise<void> | void;
		children: Snippet;
	} = $props();

	const [key, chat] = untrack(() => [item, threadId]);
	let row = $state<HTMLElement>();
	if (chat) {
		provideComments(itemComments({ item: key, root: () => row?.closest<HTMLElement>('[data-notice-scroll]') ?? null, onRead: () => onRead() }));
		onDestroy(showItemThreads(key, chat));
	}
	const unplaced = $derived(chatCommentPlacement.unplacedIds(key));
	const detached = $derived(($itemRows.find((entry) => entry.id === key)?.chat_comments ?? []).filter((comment) => unplaced.includes(comment.id)));
	const send = (reply: SendableChatComment) => postChatComment(reply, chat, get(updateRestarting), true);
</script>

{#if chat}
	<div data-comment-row data-message-id={key} bind:this={row}>
		<div data-comment-body>{@render children()}</div>
		{#if detached.length}<ChatCommentThreads messageId={key} threadId={chat} comments={detached} detached />{/if}
	</div>
	<ChatCommentSelection threadId={chat} onSendReply={send} />
{:else}
	{@render children()}
{/if}
