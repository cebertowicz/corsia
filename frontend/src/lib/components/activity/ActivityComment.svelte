<script lang="ts">
	import { tick } from 'svelte';
	import { Button } from '$lib/components/ui';
	import { keepInView } from '$lib/actions/keepInView';
	import { connectionState } from '$lib/stores/connection';
	import type { ActivityQueueItem } from '$lib/api/activityQueue';
	import { emitActed, sendItemComment } from './activityPress';

	/**
	 * The person's words to the agent that raised an Activity item, in that item's own band: a Comment
	 * button beside the item's own controls, a short field when it is pressed, then the receipt of where
	 * the words went. Commenting never settles the item, and the words travel exactly as the person's own
	 * typing in that chat would. An item with no source thread gets no control.
	 */
	let {
		item,
		/** Which kind of item this is, the word the agent's message uses for it. */
		kind,
		/** The item's title as its pane shows it: what names it in the message. */
		title,
		/** What the person has typed. The task band reads it, so Won't do and Done can carry it. */
		text = $bindable(''),
		/** The item's own controls are busy, or the server has let the item go. */
		disabled = false,
		onOpenChat,
	}: {
		item: ActivityQueueItem;
		kind: 'task' | 'decision';
		title: string;
		text?: string;
		disabled?: boolean;
		onOpenChat: (threadId: string) => void;
	} = $props();

	const threadId = $derived(item.source.thread_id);
	const offline = $derived($connectionState !== 'connected');
	const ask = $derived(threadId === null ? null : { threadId, kind, title, text });
	const off = $derived(disabled || offline || ask === null);

	let open = $state(false);
	/** A comment went: the field is gone and its receipt stands until the person writes again. */
	let sent = $state(false);
	let failed = $state(false);
	let focused = $state(false);
	let field = $state<HTMLTextAreaElement | undefined>(undefined);
	let commentButton = $state<HTMLButtonElement | undefined>(undefined);

	// The field takes focus when it opens, as every other field in a band does.
	$effect(() => {
		if (open) void tick().then(() => field?.focus());
	});

	// The item's own controls have taken the words with them, so there is nothing left in the field to say.
	$effect(() => { if (disabled && !text.trim()) open = false; });

	function openField() {
		open = true;
		sent = false;
		failed = false;
	}

	function cancel() {
		open = false;
		failed = false;
		commentButton?.focus();
	}

	/** Send what is typed, or nothing: an empty field sends nothing and keeps the button where it was. */
	function send() {
		const words = ask;
		if (!words || !words.text.trim()) return;
		const inputId = sendItemComment(words);
		emitActed(item.kind, 'comment', inputId === null ? 'failed' : 'succeeded');
		if (inputId === null) {
			// Nothing went, so the words stay where the person left them.
			failed = true;
			return;
		}
		open = false;
		sent = true;
		text = '';
	}
</script>

{#if ask === null}
	<!-- An item with no source thread has nobody to comment to. -->
{:else if open}
	<div class="cmt">
		<textarea
			class="cmt-field" rows="2" use:keepInView={{ enabled: focused }} bind:this={field}
			onfocus={() => { focused = true; }} onblur={() => { focused = false; }}
			onkeydown={(event) => { if (event.key === 'Escape') { event.preventDefault(); cancel(); } }}
			bind:value={text} disabled={off} placeholder="Say something to the agent that raised this"
			aria-label="Comment"></textarea>
		<div class="cmt-actions">
			<Button size="sm" variant="ghost" disabled={off} onclick={cancel}>Cancel</Button>
			<Button size="sm" variant="primary" disabled={off || !text.trim()} onclick={send}>Send</Button>
		</div>
		{#if failed}<p class="cmt-failure" role="alert">Couldn’t send. Try again.</p>{/if}
	</div>
{:else}
	<Button size="sm" variant="ghost" bind:el={commentButton} disabled={off} onclick={openField}>Comment</Button>
	{#if sent}
		<p class="cmt sent" role="status">Sent to {item.source.thread_label}
			<Button size="sm" variant="ghost" disabled={off} onclick={() => onOpenChat(threadId ?? '')}>Open chat</Button>
		</p>
	{/if}
{/if}

<style>
	/* The band's action row is the item's own controls; this control joins it, and while its field or its
	   receipt is up the row gives them a line of their own instead of squeezing the buttons. */
	:global(.rb-dock .rb-actions:has(.cmt)), :global(.rb-capsule .rb-actions:has(.cmt)) { flex-wrap: wrap; width: 100%; }
	.cmt { flex: 1 0 100%; display: flex; flex-wrap: wrap; align-items: flex-start; gap: var(--space-2); }
	/* The field's own look is the Decision pane's free-text field: one hairline, one radius, the same tokens. */
	.cmt-field {
		flex: 1 1 12rem; min-width: 0; box-sizing: border-box; padding: var(--space-2);
		border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); background: var(--bg-primary);
		color: var(--text-primary); font: inherit; font-size: var(--text-subhead); resize: vertical;
	}
	.cmt-field::placeholder { color: var(--text-tertiary); }
	.cmt-field:focus { outline: 2px solid var(--accent); outline-offset: -2px; }
	.cmt-actions { display: flex; align-items: center; gap: var(--space-1); margin-left: auto; }
	/* Below the band's own narrow breakpoint the field takes the row's whole width and Cancel and Send the row under
	   it, right-aligned, as the band's own note does there. 48rem is the app's 768px phone breakpoint. */
	@media (max-width: 48rem) {
		.cmt-field { flex: 1 0 100%; order: 1; }
		.cmt-actions { flex: 1 0 100%; order: 2; justify-content: flex-end; margin-left: 0; }
	}
	.cmt-failure { flex: 1 0 100%; margin: 0; text-align: right; color: var(--red-text); font-size: var(--text-footnote); }
	.sent { flex: 1 0 100%; display: flex; align-items: center; justify-content: flex-end; gap: var(--space-1); margin: 0; color: var(--text-secondary); font-size: var(--text-footnote); }
</style>