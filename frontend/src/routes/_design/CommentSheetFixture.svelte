<script lang="ts">
	import AdaptiveDrawer from '$lib/components/ui/AdaptiveDrawer.svelte';
	import Popover from '$lib/components/ui/Popover.svelte';
	import CommentComposer from '$lib/components/comments/CommentComposer.svelte';
	import CommentThread from '$lib/components/comments/CommentThread.svelte';
	import type { CommentThreadData } from '$lib/components/comments/CommentThreadData';

	/**
	 * The comment boxes as a client-only fixture: a new-comment composer (`kind=draft`) or one thread with its reply field
	 * (`kind=reply`), on a document's text, an image or a chat message (`subject`), in the holder each one opens in
	 * (`holder`): the phone sheet, with the props the document and chat sheets pass, or the desktop card popover, anchored
	 * low enough that its room is short. Loaded through `?frame=comment-sheet` so it owns its own viewport.
	 */
	let { kind = 'draft', text = '', subject = 'text', holder = 'sheet' }: { kind?: 'draft' | 'reply'; text?: string; subject?: 'text' | 'image' | 'chat'; holder?: 'sheet' | 'popover' } = $props();
	let replyText = $state('');
	$effect(() => { replyText = text; });
	const agents = [{ id: 'a1', name: 'Governance & Scopes' }, { id: 'a2', name: 'Product Experience' }];
	// A chat comment has no resolver for who gets it, and no agent tags.
	const chat = $derived(subject === 'chat');
	const comment = $derived<CommentThreadData>({
		id: 'c1', anchor: subject === 'image' ? '' : 'Move the decision above the actions row', author: 'agent-1', authorKind: 'agent',
		text: 'Could we keep the old wording here?', at: 'now', resolved: false, replies: [], replyGoesTo: chat ? undefined : agents,
	});
	// The card's anchor: low on a desktop page, so the popover below it has less room than a long comment.
	const anchor = () => new DOMRect(560, Math.round(window.innerHeight * 0.62), 240, 20);
	const noop = () => {};
</script>

{#snippet box()}
	{#if kind === 'draft'}
		<CommentComposer quote={subject === 'image' ? '' : 'Move the decision above the actions row'} label={subject === 'image' ? 'Point on the image' : ''} mentions={!chat} body={text} goesTo={chat ? undefined : { state: 'agent', agents }} onSubmit={async () => {}} onCancel={noop} />
	{:else}
		<CommentThread {comment} showReply chatSurface={chat} bind:replyText onReply={async () => {}} />
	{/if}
{/snippet}

<div class="page-stub">Document</div>
{#if holder === 'popover'}
	<Popover fill {anchor} placement="bottom" open onClose={noop} initialFocus="textarea">
		<div class="card">{@render box()}</div>
	</Popover>
{:else}
	<!-- The document's and chat's sheet: it keeps the text above it, is opaque, and a draft fills it, so the box gives way when room is short. -->
	<AdaptiveDrawer keepsText fill={kind === 'draft'} opaque ariaLabel="Document comments" heading={kind === 'draft' ? 'New comment' : 'Comments'} doneLabel="Close" followKeyboard onClose={noop}>
		{@render box()}
	</AdaptiveDrawer>
{/if}

<style>
	.page-stub { padding: var(--space-6); color: var(--text-tertiary); }
	.card { display: flex; flex-direction: column; min-height: 0; }
</style>
