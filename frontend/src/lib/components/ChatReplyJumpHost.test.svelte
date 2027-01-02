<script lang="ts">
	import { untrack } from 'svelte';
	import ChatCommentSelection from './ChatCommentSelection.svelte';
	import ChatMarginColumn from './ChatMarginColumn.svelte';
	import { createChatCommentMargin } from './chatCommentMargin.svelte';
	import { createChatReplyJumper, type JumpPort } from './chatReplyJump';

	/** Test host for the jump to a comment's new reply, wired the way `ChatPanel` wires it: the transcript's highlights, the real margin column while it is up, and the jump, sharing the chat's own margin state. */
	let { scroller, column = true, port, ready }: { scroller: HTMLElement; column?: boolean; port: Omit<JumpPort, 'pickCard'>; ready: (jumper: ReturnType<typeof createChatReplyJumper>, margin: ReturnType<typeof createChatCommentMargin>) => void } = $props();
	const margin = createChatCommentMargin(() => null, () => false);
	untrack(() => ready(createChatReplyJumper({ ...port, pickCard: margin.pickCard }), margin));
</script>

<div data-picked={margin.selectedId ?? ''}></div>
{#if column}
	<ChatMarginColumn threadId="thread" {scroller} selectedId={margin.selectedId} onSelect={(id) => { margin.selectedId = id; }} onSendReply={() => Promise.resolve()} />
{/if}
<ChatCommentSelection threadId="thread" marginComments={column} bind:selectedCommentId={margin.selectedId} onSendReply={() => Promise.resolve()} />
