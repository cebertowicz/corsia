<script lang="ts">
	import { keepTyped } from '$lib/actions/keepTyped';
	import { untrack } from 'svelte';
	import { autosize } from '$lib/actions/autosize';
	import Field from '$lib/components/ui/Field.svelte';
	import CommentQuote from './CommentQuote.svelte';
	import MentionPicker from './MentionPicker.svelte';
	import RecipientLine from './RecipientLine.svelte';
	import { recipientNames, type Recipient } from './recipients';
	import { createMentionSelection, type MentionOccurrence } from './mentionSelection';
	import { keptCommentDrafts, showsDraft } from '$lib/stores/keptCommentDrafts.svelte';
	import { failedLine as lineOf } from '$lib/stores/draftKept';
	import { SENDING } from '$lib/stores/unsentComments.svelte';
	let input = $state<HTMLTextAreaElement>();
	let picker = $state<MentionPicker>();

	let { quote, label = '', body = '', fieldLabel = 'Comment', placeholder = 'Comment, or @ to tag an agent', disabledReason = '', submitLabel = 'Comment', submittingLabel = 'Posting…', pending = false, sending = false, error = '', retryable = true, retainText = false, onBody, onSubmit, onCancel, mentions = true, goesTo = undefined, onRetry, selectedTags = createMentionSelection(), onEscape, selection = null, onSelection, shownKey = '' }: {
		quote: string;
		/** What the comment is on when it is not text, such as a box on an image; shown in place of the quote. */
		label?: string;
		body?: string;
		fieldLabel?: string;
		placeholder?: string;
		disabledReason?: string;
		submitLabel?: string;
		submittingLabel?: string;
		pending?: boolean;
		/** It was pressed and goes on its own (`unsentComments`): the button reads SENDING and is held, the field stays editable, and an edit stops it. Its own press reads `submittingLabel`. */
		sending?: boolean;
		error?: string;
		/** False when no press can get past `error` (a deleted chat): the box drops its Retry and keeps Cancel and the text. */
		retryable?: boolean;
		retainText?: boolean;
		mentions?: boolean;
		/** Who a new comment goes to, from the document's resolver; absent where the caller does not know (chat comments). */
		goesTo?: { state: 'agent' | 'none' | 'loading' | 'error'; agents?: Recipient[] };
		onRetry?: () => void;
		selectedTags?: ReturnType<typeof createMentionSelection>;
		onBody?: (text: string) => void;
		onSubmit: (text: string, taggedAgentIds: string[], mentions: MentionOccurrence[]) => Promise<void>;
		onCancel: () => void;
		/** Escape, when it should close without discarding the text (as a click outside does); Cancel by default. */
		onEscape?: () => void;
		/** The caret the field takes when it mounts (the same draft drawn in another form), and each place it moves to. */
		selection?: [number, number] | null;
		onSelection?: (selection: [number, number]) => void;
		/** The kept draft this box shows (`keptCommentDrafts`): a failed post says why in it, not in a toast, while it is on screen. */
		shownKey?: string;
	} = $props();
	let text = $state(untrack(() => body));
	$effect(() => { const field = input; if (field) untrack(() => { if (selection) field.setSelectionRange(...selection); }); });
	const saveSelection = () => { if (input) onSelection?.([input.selectionStart, input.selectionEnd]); };
	const explanationId = $props.id();
	// Why a post failed, and that this device does not keep the draft while it does not: one line under the box.
	const failedLine = $derived(lineOf(error, keptCommentDrafts.notKept(shownKey)));
	// The agents the person tags in the text also get it: the line adds each one as they are picked or typed.
	const tagged = $derived(mentions && picker ? picker.occurrences(text).map((item) => ({ id: item.agent_id, name: text.slice(item.start, item.end).replace(/^@/, '') })) : []);
	const names = $derived(recipientNames(goesTo?.state === 'agent' ? goesTo.agents ?? [] : [], tagged));
	let posting = $state(false);
	$effect(() => {
		text;
		untrack(() => onBody?.(text));
	});
	async function submit() {
		const value = text.trim();
		if (!value || posting || pending || sending || disabledReason || (error && !retryable)) return;
		posting = true;
		const offset = text.length - text.trimStart().length;
		const mentions = (picker?.occurrences(text) ?? []).map(item => ({ ...item, start: item.start - offset, end: item.end - offset }));
		try { await onSubmit(value, [...new Set(mentions.map(item => item.agent_id))], mentions); if (!retainText) { selectedTags.clear(); text = ''; } }
		catch { /* onSubmit reports its own failure; keep the draft for a retry. */ }
		finally { posting = false; }
	}
	function onKey(event: KeyboardEvent) {
		if ((event.metaKey || event.ctrlKey) && event.key === 'Enter') void submit();
		// Escape that closes keeps the text and its tags, as a click outside does; only Cancel drops them.
		if (event.key === 'Escape') { if (!onEscape) selectedTags.clear(); (onEscape ?? onCancel)(); }
	}
</script>

<div class="composer" use:showsDraft={shownKey}>
	<div class="quote-wrap" data-composer-quote><CommentQuote {quote} {label} /></div>
	{#if mentions}<MentionPicker bind:this={picker} {input} {selectedTags} />{/if}
	<!-- The part that gives first when the box is short of room, then the quote; a popover reads from both the least height the box needs. -->
	<div class="input-wrap" data-composer-field>
		<Field variant="nested" hideLabel label={fieldLabel} labelFor={`${explanationId}-body`}>
			<textarea use:keepTyped bind:this={input} id={`${explanationId}-body`} data-drawer-autofocus rows="1" {placeholder} readonly={pending} bind:value={text} use:autosize={text} onkeydown={onKey} oninput={saveSelection} onselect={saveSelection} onkeyup={saveSelection} onpointerup={saveSelection}></textarea>
		</Field>
	</div>
	{#if goesTo}<RecipientLine {names} none="No agent gets this comment." notice={goesTo.state === 'loading' || goesTo.state === 'error' ? goesTo.state : null} {onRetry} />{/if}
	<div class="actions">
		<button class="cancel" onclick={() => { selectedTags.clear(); onCancel(); }}>Cancel</button>
		{#if !error || retryable}<button class="submit" disabled={!text.trim() || posting || pending || sending || !!disabledReason} aria-describedby={disabledReason ? explanationId : undefined} onclick={() => void submit()}>{posting || pending ? submittingLabel : sending ? SENDING : error ? 'Retry' : submitLabel}</button>{/if}
	</div>
	{#if disabledReason}<p id={explanationId} class="selection-reason">{disabledReason}</p>{/if}
	{#if failedLine}<p class="selection-reason failed" role="alert">{failedLine}</p>{/if}
</div>

<style>
	.composer { display: flex; flex-direction: column; min-height: 0; gap: 8px; }
	.quote-wrap { flex: none; }
	/* In a box with less room than its parts, only the field gives: it shrinks and scrolls its own text down to one row, and below that the popover or sheet scrolls as a whole.
	   The picker, the recipient line and the actions never shrink into what is beside them, so nothing overlaps. The picker sits at the composer's level, its top padding doing the gap the field's wrapper used to. */
	.composer > :global(.mention-region) { flex: none; margin-bottom: calc(-1 * var(--space-2)); }
	.input-wrap { display: flex; flex-direction: column; flex: 1 1 auto; min-height: var(--space-7); }
	/* A chat's box in a window too short for it: once the field is down to one row the quote gives way too, so Cancel and Comment stay in view.
	   It goes whole, with the gap under it, never as a cut line: in a wrapping column whose first item is empty, a quote that no longer fits moves
	   to a second column, outside the clip. The last item is a pixel of slack, so the sliver it loses while the field gives doesn't move it. */
	:global(.comment-dialog) .input-wrap { flex-shrink: 1000; }
	:global(.comment-dialog) .quote-wrap { display: flex; flex-flow: column wrap; flex: 0 1 auto; min-height: 0; margin-bottom: -8px; overflow: clip; }
	:global(.comment-dialog) .quote-wrap::before { content: ''; flex: none; width: 100%; }
	:global(.comment-dialog) .quote-wrap::after { content: ''; flex: none; height: 1px; }
	:global(.comment-dialog) .quote-wrap > :global(*) { box-sizing: border-box; flex: none; width: 100%; padding-bottom: 7px; }
	/* A touch field is a full target (text-field.css), so its row stops shrinking there, before it runs into the buttons. */
	@media (pointer: coarse) { .input-wrap { min-height: var(--touch-target); } }
	.input-wrap :global(.field) { display: flex; flex-direction: column; flex: 1 1 auto; min-height: 0; align-items: stretch; }
	.input-wrap :global(.c) { flex: 1 1 auto; flex-direction: column; min-height: 0; align-items: stretch; }
	.input-wrap textarea { flex: 1 1 auto; min-height: 0; }
	.actions { flex: none; display: flex; justify-content: flex-end; gap: 8px; }
	button { font-family: inherit; font-size: var(--text-footnote); font-weight: var(--fw-medium); cursor: pointer; }
	.cancel { padding: 5px 8px; border: none; background: none; color: var(--text-secondary); }
	.submit { padding: 6px 14px; border: none; border-radius: var(--radius-sm); background: var(--accent-fill); color: var(--accent-on-fill); }
	.submit:disabled { opacity: .4; cursor: default; }
	/* At touch widths each button is a full target, a target's width apart, so a miss on Cancel never posts. */
	@media (pointer: coarse), (max-width: 768px) { .actions { gap: var(--touch-target); } .actions button { min-width: var(--touch-target); min-height: var(--touch-target); } }
	.selection-reason { margin: 0; color: var(--text-secondary); font-size: var(--text-footnote); }
	/* Why a post failed: the box is the one place it shows, so it reads as an error, in the colour a reply's failure line uses. */
	.selection-reason.failed { color: var(--red-text); }
</style>
