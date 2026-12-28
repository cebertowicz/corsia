<script lang="ts">
	import { untrack } from 'svelte';
	import { pickChatCard } from '$lib/stores/docComments';
	import ChatCommentSelection from './ChatCommentSelection.svelte';
	import ChatMarginColumn from './ChatMarginColumn.svelte';
	import { createChatReplyJumper, type JumpPort } from './chatReplyJump';

	/** Test host for the jump to a comment's new reply, wired the way `ChatPanel` wires it: the transcript's highlights, the real margin column while it is up, and the jump, sharing one picked id. */
	let { scroller, column = true, port, ready }: { scroller: HTMLElement; column?: boolean; port: Omit<JumpPort, 'pickCard'>; ready: (jumper: ReturnType<typeof createChatReplyJumper>) => void } = $props();
	let selectedCommentId = $state<string | null>(null);
	untrack(() => ready(createChatReplyJumper({ ...port, pickCard: id => pickChatCard(id, picked => { selectedCommentId = picked; }) })));
</script>

<div data-picked={selectedCommentId ?? ''}></div>
{#if column}
	<ChatMarginColumn threadId="thread" {scroller} selectedId={selectedCommentId} onSelect={(id) => { selectedCommentId = id; }} onSendReply={() => Promise.resolve()} />
{/if}
<ChatCommentSelection threadId="thread" marginComments={column} bind:selectedCommentId onSendReply={() => Promise.resolve()} />
