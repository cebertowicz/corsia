<script lang="ts">
	import { tick } from 'svelte';
	import { Button } from '$lib/components/ui';
	import { keepInView } from '$lib/actions/keepInView';
	import { blockSlot } from '$lib/slotMotion';
	import { autosize } from '$lib/actions/autosize';
	import { connectionState } from '$lib/stores/connection';
	import type { ActivityQueueItem } from '$lib/api/activityQueue';
	import { emitActed, sendItemComment } from './activityPress';

	/**
	 * The person's words to the agent that raised an Activity item, in that item's own band: a Comment
	 * button beside the item's own controls, and a short field when it is pressed. Once the words go, the
	 * same place holds Open chat, where the agent's reply will be, and the band's own line says they went
	 * (the pane reads `sent`): the row keeps its height and nothing moves. Commenting never settles the
	 * item, and the words travel exactly as the person's own typing in that chat would. An item with no
	 * source thread gets no control.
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
		/** The field is up. The pane reads it so Send is the band's one filled button while it is. */
		open = $bindable(false),
		/** A comment went. The pane reads it to say so in the band's line; it lasts until the item is left. */
		sent = $bindable(false),
		onOpenChat,
	}: {
		item: ActivityQueueItem;
		kind: 'task' | 'decision';
		title: string;
		text?: string;
		disabled?: boolean;
		open?: boolean;
		sent?: boolean;
		onOpenChat: (threadId: string) => void;
	} = $props();

	const threadId = $derived(item.source.thread_id);
	const offline = $derived($connectionState !== 'connected');
	const ask = $derived(threadId === null ? null : { threadId, kind, title, text });
	const off = $derived(disabled || offline || ask === null);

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
		failed = false;
	}

	function cancel() {
		open = false;
		failed = false;
		// The Comment button comes back on the next render; focus returns to it there.
		void tick().then(() => commentButton?.focus());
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
		// Focus stays in the band: the button in Comment's place, now Open chat.
		void tick().then(() => commentButton?.focus());
	}
</script>

{#if ask === null}
	<!-- An item with no source thread has nobody to comment to. -->
{:else if open}
	<!-- The field grows in where it lands and closes the same way, so the band grows and shrinks rather than jumps. -->
	<div class="cmt" in:blockSlot out:blockSlot>
		<textarea
			class="cmt-field" rows="2" use:keepInView={{ enabled: focused }} bind:this={field}
			onfocus={() => { focused = true; }} onblur={() => { focused = false; }}
			onkeydown={(event) => { if (event.key === 'Escape') { event.preventDefault(); cancel(); } }}
			bind:value={text} use:autosize={text} disabled={off}
			placeholder={kind === 'decision' ? 'Ask or tell the agent something. This doesn’t answer the decision.' : 'Say something to the agent that raised this'}
			aria-label="Comment"></textarea>
		<div class="cmt-actions">
			<Button size="sm" variant="ghost" disabled={off} onclick={cancel}>Cancel</Button>
			<Button size="sm" variant="primary" disabled={off || !text.trim()} onclick={send}>Send</Button>
		</div>
		<!-- Only when the socket closed between the press and the send: the chat's own composer says the same. -->
		{#if failed}<p class="cmt-failure" role="alert">Connection lost before CORSIA could accept this. Your words are still here.</p>{/if}
	</div>
{:else if sent}
	<span class="cmt-ctl"><Button size="sm" variant="ghost" bind:el={commentButton} disabled={off} onclick={() => onOpenChat(threadId ?? '')}>Open chat</Button></span>
{:else}
	<span class="cmt-ctl"><Button size="sm" variant="ghost" bind:el={commentButton} disabled={off} onclick={openField}>Comment</Button></span>
{/if}

<style>
	/* The band's action row is the item's own controls; this control joins it, and while its field or its
	   receipt is up the row gives them a line of their own instead of squeezing the buttons. */
	:global(.rb-dock .rb-actions:has(.cmt)), :global(.rb-capsule .rb-actions:has(.cmt)) { flex-wrap: wrap; width: 100%; }
	/* Comment, Won't do and Done (or Comment and Answer) do different things, so they sit one target apart — or one
	   --rb-control-gap apart where the band is narrow enough that a target's worth between them pushes one onto a row
	   of its own. The band sets that number, and outside Activity's dock it is unset and the target gap is what you get. */
	:global(.rb-actions.rb-actions:has(.cmt-ctl, .cmt)) { column-gap: var(--rb-control-gap, var(--touch-target)); }
	/* Where the item pane is narrow (beside the list, or with the Workspace panel open), the row wraps instead of pushing
	   Won't do and Done past the band's edge; the closing control stays last, at the trailing edge. */
	:global(.rb-dock .rb-actions.rb-actions:has(.cmt-ctl, .cmt)) { flex: 0 1 auto; flex-wrap: wrap; min-width: 0; max-width: 100%; row-gap: var(--space-2); }
	.cmt-ctl { display: contents; }
	.cmt {
		flex: 1 0 100%; min-width: 0; display: flex; flex-wrap: wrap; align-items: flex-start; gap: var(--space-2);
	}
	/* The field's own look is the Decision pane's free-text field: one hairline, one radius, the same tokens. It is as tall
	   as its text, from two lines to six, and scrolls past the cap: the action fits its own height, so a long note is read
	   rather than typed into a window. `lh` needs a line-height of its own to mean anything, and 1.3 is the height the two
	   rows already had. */
	.cmt-field {
		flex: 1 1 12rem; min-width: 0; box-sizing: border-box; padding: var(--space-2);
		border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); background: var(--bg-primary);
		color: var(--text-primary); font: inherit; font-size: var(--text-subhead); line-height: var(--lh-tight);
		min-height: calc(2lh + 2 * var(--space-2) + 0.125rem); max-height: calc(6lh + 2 * var(--space-2) + 0.125rem);
	}
	.cmt-field::placeholder { color: var(--text-tertiary); }
	.cmt-field:focus { outline: 2px solid var(--accent); outline-offset: -2px; }
	/* In a pane too narrow for Cancel and Send side by side, Send wraps under Cancel, both at the trailing edge. The
	   band's own gap is theirs too, so the two rows space alike. */
	.cmt-actions { display: flex; flex-wrap: wrap; justify-content: flex-end; align-items: center; min-width: 0; column-gap: var(--rb-control-gap, var(--touch-target)); row-gap: var(--space-2); margin-left: auto; }
	/* Below the band's own narrow breakpoint the field takes the row's whole width and Cancel and Send the row under
	   it, right-aligned, as the band's own note does there. 48rem is the app's 768px phone breakpoint. */
	@media (max-width: 48rem) {
		.cmt-field { flex: 1 0 100%; order: 1; }
		.cmt-actions { flex: 1 0 100%; order: 2; justify-content: flex-end; margin-left: 0; }
	}
	/* The same row, keyed on the band's own width rather than the window's: the item pane is narrow beside the list
	   or with the Workspace panel open at any window width. `activity-band` is the container ReviewBarShell declares
	   on Activity's dock. 22rem is 352px — the field's 12rem basis, this row's 8px gap, and Cancel, the 44px target
	   gap and Send come to 343px — so the two stay side by side only where they fit. A window between about 448px and
	   the phone breakpoint keeps the viewport rule above; only the band's own width decides here. */
	@container activity-band (max-width: 22rem) {
		.cmt-field { flex: 1 0 100%; order: 1; }
		.cmt-actions { flex: 1 0 100%; order: 2; justify-content: flex-end; margin-left: 0; }
	}
	.cmt-failure { flex: 1 0 100%; margin: 0; text-align: right; color: var(--red-text); font-size: var(--text-footnote); }
</style>