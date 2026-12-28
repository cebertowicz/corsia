<script lang="ts">
	import { tick, type Snippet } from 'svelte';
	import CommentThread from './CommentThread.svelte';
	import type { CommentThreadData } from './CommentThreadData';
	import { createMentionSelection, type MentionOccurrence } from './mentionSelection';
	import { groupRows } from '$lib/docImageComments';
	import { plainQuote } from '$lib/plainQuote';
	import CommentQuote from './CommentQuote.svelte';
	import { leaveRow } from '$lib/actions/leaveRow';
	import { commentTurn } from '$lib/ws/commentTurn';
	import { keptCommentDrafts, replyDraftKey } from '$lib/stores/keptCommentDrafts.svelte';
	type Comment = CommentThreadData & { review?: boolean };
	/** A card whose text was deleted draws that text itself (quote and "This text isn’t in the document"), so its header carries no quote line of its own. Mirrors the `hideOrphan` the card is given. */
	const showsOwnQuote = (comment: Comment) => comment.refusalKind !== 'no_such_file' && !!comment.orphaned && !!comment.detached && !!comment.anchor && !(documentOrder && !underTextChanged);
	// A live row never drawn has no text to go to yet; its card line says why (4.2).
	const unplaced = (comment: Comment) => !comment.drawn && (comment.placement === 'placing' || comment.placement === 'not_placed');
	let { comments, docPath = null, linkThread = null, documentOrder = false, focusedId = null, focusedIds = null, candidateOrder = null, hoveredId = null, ringId = null, onHover, scrollOnFocus = true, onFocus, pressKeepsPlace = false, onReply, onResolve, onAgree, onDecision, onViewed, onMovePin, tagColor, groupOf, groupHead, diagramOf, cellLabel, decisionErrors = {}, decisionErrorReferences = {}, readOnly = false, reopenReachesOwner = false, focusReply = false, showReply = false, keepReplyVisible = false, actionsAbove = false, draftScope = '', leavingIds = new Set<string>(), keptIds = new Set<string>(), reduced = false, flat = false, underTextChanged = false, restCards = false, replyView = 'recent', onOpenThread }: {
		comments: Comment[];
		docPath?: string | null;
		/** The chat whose pane shows this document: a link pressed in a comment opens there. */
		linkThread?: string | null;
		documentOrder?: boolean;
		focusedId?: string | null;
		focusedIds?: string[] | null;
		candidateOrder?: string[] | null;
		/** Image comments: the one whose tag is hovered or focused lights its card, and hovering or focusing a card reports it. */
		hoveredId?: string | null;
		/** The thread whose text is under the pointer: its card wears the focused ring only. The pick (`focusedId`) alone opens a card. */
		ringId?: string | null;
		onHover?: (id: string | null) => void;
		/** Off where the caller scrolls the list to the focused card itself. */
		scrollOnFocus?: boolean;
		onFocus?: (id: string) => void;
		/** Passed to each card: a press inside the focused card does not call `onFocus` (the document surface only). */
		pressKeepsPlace?: boolean;
		/** `draftKey` is the reply's key in `keptCommentDrafts`, which holds its text until it posts. */
		onReply?: (id: string, text: string, taggedAgentIds: string[], mentions: MentionOccurrence[], draftKey: string) => Promise<void>;
		onResolve?: (id: string, resolved: boolean) => void;
		onAgree?: (id: string, agreed: boolean) => void;
		onDecision?: (id: string, decision: 'accept' | 'reject') => Promise<void>;
		onViewed?: (id: string, replyId: string) => Promise<void>;
		/** Image comments: place a pin again, and the colour of each one's numbered tag. */
		onMovePin?: (id: string) => void;
		tagColor?: (comment: Comment) => string;
		/** In document order, comments with the same key (one image's) sit together under `groupHead`. */
		groupOf?: (comment: Comment) => string | null;
		groupHead?: Snippet<[Comment[]]>;
		diagramOf?: (comment: Comment) => boolean;
		/** Presentation-only cell context, derived from the current document and anchor offsets. */
		cellLabel?: (comment: Comment) => string | null;
		decisionErrors?: Record<string, string>;
		/** The short error reference each of those failures carries, drawn under its words. */
		decisionErrorReferences?: Record<string, string>;
		readOnly?: boolean;
		reopenReachesOwner?: boolean;
		/** An image tag opened its thread, so the reply field receives focus. */
		focusReply?: boolean;
		/** A text jump exposes the selected thread's reply field. */
		showReply?: boolean;
		/** A sheet owns the card scroller, so a shortened visual viewport keeps its reply field visible. */
		keepReplyVisible?: boolean;
		/** The sheet's header row carries the one thread's Agree and Resolve. */
		actionsAbove?: boolean;
		/**
		 * The document or image the replies are written on (`documentDraftKey`, `imageDraftKey`). Each reply being typed, with
		 * its tags, caret and any failure, is kept in `keptCommentDrafts` under it, so it outlives this list and its viewer.
		 */
		draftScope?: string;
		/** Threads easing out of the list before the caller removes them (a resolved card whose reply was sent or cleared). */
		leavingIds?: ReadonlySet<string>;
		/** Threads resolved by someone else while a reply to them was being typed; each shows as its full card. */
		keptIds?: ReadonlySet<string>;
		/** Reduced motion: a leaving row fades and nothing slides. */
		reduced?: boolean;
		/** The card's own label, or the list's "Text changed" title, already says the text changed, so a thread that lost its text shows its quote without that prefix. */
		underTextChanged?: boolean;
		/** Rows draw flat, with no card of their own, where the list sits inside a surface that is the card (the orphans drawer). */
		flat?: boolean;
		/** The margin column: a card nobody has picked is author, time and text (and a suggestion's edit); its quote line and Reply field show once it is picked. */
		restCards?: boolean;
		/** How each thread's replies show (CommentThread). */
		replyView?: 'recent' | 'all' | 'summary';
		/** A summarised thread's replies row opens it whole. */
		onOpenThread?: (id: string) => void;
	} = $props();
	// The selected thread is the one the person is on: this page holds its writer turn.
	const turnOwner = {};
	$effect(() => { commentTurn()?.show(turnOwner, readOnly ? null : focusedId); });
	const keyOf = (id: string) => replyDraftKey(draftScope, id);
	const draftOf = (id: string) => keptCommentDrafts.get(keyOf(id));
	$effect(() => { const hasText = !!focusedId && !!draftOf(focusedId)?.body.trim(); commentTurn()?.draft(turnOwner, hasText); });
	$effect(() => () => commentTurn()?.close(turnOwner));
	/** Tags for a field with nothing kept yet; a kept reply carries its own. */
	const freshTags = new Map<string, ReturnType<typeof createMentionSelection>>();
	function tagsFor(id: string) {
		const kept = draftOf(id)?.mentionSelection;
		if (kept) return kept;
		let tags = freshTags.get(id);
		if (!tags) { tags = createMentionSelection(); freshTags.set(id, tags); }
		return tags;
	}
	const reply = (id: string, text: string, taggedAgentIds: string[], mentions: MentionOccurrence[]) => onReply!(id, text, taggedAgentIds, mentions, keyOf(id));
	let heldOrder = $state<string[] | null>(null);
	const ordered = $derived(heldOrder ? [...comments].sort((a, b) => {
		const rank = (id: string) => { const index = heldOrder!.indexOf(id); return index < 0 ? Infinity : index; };
		return rank(a.id) - rank(b.id);
	}) : comments);
	let listElement = $state<HTMLElement>();
	$effect(() => {
		if (!focusedIds) return;
		void tick().then(() => listElement?.querySelector<HTMLButtonElement>('[data-comment-id].focused .ct-num')?.focus({ preventScroll: true }));
	});
	const rows = $derived.by(() => {
		const candidates = new Set(candidateOrder ?? []);
		const first = (a: Comment, b: Comment) => Number(candidates.has(b.id)) - Number(candidates.has(a.id));
		const list = !groupOf && candidates.size ? [...ordered].sort(first) : ordered;
		const grouped = groupRows(list, groupOf ?? (() => null));
		return groupOf && candidates.size ? grouped.map((row) => row.key === null ? row : { ...row, comments: [...row.comments].sort(first) }) : grouped;
	});
	function holdCardOrder(event: FocusEvent) {
		if (heldOrder !== null) return;
		if ((event.target as HTMLElement)?.closest('[data-comment-id]')) heldOrder = comments.map((comment) => comment.id);
	}
	function releaseCardOrder(event: FocusEvent) {
		const card = (event.target as HTMLElement)?.closest('[data-comment-id]');
		if (!(event.relatedTarget instanceof Node) || !card?.contains(event.relatedTarget)) heldOrder = null;
	}
	function leaveCard(event: FocusEvent) {
		const card = event.currentTarget as HTMLElement;
		if (!(event.relatedTarget instanceof Node) || !card.contains(event.relatedTarget)) onHover?.(null);
	}
	const shownQuote = (comment: Comment) => comment.orphaned || comment.review ? null : cellLabel?.(comment) ?? null;
	// Cards keep the caller's order and one each block: a thread whose section changes only changes its heading, because moving its card would take the person out of the reply box.
	const sectionOf = (comment: Comment) => comment.resolved ? 'Resolved' : comment.review ? 'Review comments' : comment.refusalKind === 'no_such_file' ? 'Document deleted' : comment.orphaned ? 'Text changed' : 'Open comments';
	const current = $derived(comments.filter((comment) => !comment.resolved || keptIds.has(comment.id)));
	const resolved = $derived(comments.filter((comment) => comment.resolved && !keptIds.has(comment.id)));
</script>

{#if comments.length === 0}<p class="empty">No comments yet.</p>{/if}
<div class="list" bind:this={listElement} data-doc-path={docPath} data-link-thread={linkThread} role="region" aria-label="Comment threads" onfocusin={holdCardOrder} onfocusout={releaseCardOrder}>
	{#if documentOrder}
		{#each rows as row (row.key ?? row.comments[0].id)}
			<!-- In the margin an image's thumbnail and caption sit inside the top of its first card; in a list they head the image's cards. -->
			{#if row.key !== null && !restCards}{@render groupHead?.(row.comments)}{/if}
			{#each row.comments as comment (comment.id)}
			{@const region = comment.regionNumber != null}
			<!-- An image comment's card and its mark light up together; the card itself selects its tag, so it needs no link. -->
			<!-- svelte-ignore a11y_no_static_element_interactions -->
			<div
				data-comment-id={comment.id}
				class:focused={focusedIds ? focusedIds.includes(comment.id) : focusedId === comment.id}
				use:leaveRow={{ leaving: leavingIds.has(comment.id), reduced }}
				onpointerenter={region && onHover ? () => onHover(comment.id) : undefined}
				onpointerleave={region && onHover ? () => onHover(null) : undefined}
				onfocusin={region && onHover ? () => onHover(comment.id) : undefined}
				onfocusout={region && onHover ? leaveCard : undefined}
			>
				{#snippet header()}
					{#if restCards && row.key !== null && comment === row.comments[0]}{@render groupHead?.(row.comments)}{/if}
					{#if !region && !showsOwnQuote(comment)}
						<button type="button" class="comment-jump press-tint" class:rest={restCards && focusedId !== comment.id} data-comment-jump disabled={unplaced(comment)} aria-describedby={unplaced(comment) ? `comment-placement-${comment.id}` : undefined} onclick={(event) => { event.stopPropagation(); onFocus?.(comment.id); }} aria-label={comment.refusalKind === 'no_such_file' ? 'Show comment: document deleted' : comment.orphaned || comment.review ? 'Show comment: text unavailable' : comment.anchor ? `Go to text: ${shownQuote(comment) ?? plainQuote(comment.anchor)}` : 'Go to text'}>
							{#if comment.refusalKind === 'no_such_file'}Document deleted{comment.anchor ? `: “${plainQuote(comment.anchor)}”` : ''}{:else if comment.review || comment.orphaned}{@const lead = comment.review ? 'Review comment' : underTextChanged ? '' : 'Text changed'}{lead}{lead && comment.anchor ? ': ' : ''}{comment.anchor ? `“${plainQuote(comment.anchor)}”` : ''}{:else}{shownQuote(comment) ?? (comment.anchor ? `“${plainQuote(comment.anchor)}”` : 'Go to text')}{/if}
						</button>
					{/if}
				{/snippet}
				<CommentThread {actionsAbove} selectedTags={tagsFor(comment.id)} kept={keptIds.has(comment.id)} bind:replyText={() => draftOf(comment.id)?.body ?? "", (text) => keptCommentDrafts.keepReply(keyOf(comment.id), text, tagsFor(comment.id))} replySelection={draftOf(comment.id)?.selection ?? null} onReplySelection={(selection) => keptCommentDrafts.select(keyOf(comment.id), selection)} replyError={draftOf(comment.id)?.error ?? ''} replyKey={keyOf(comment.id)} {comment} {header} diagram={diagramOf?.(comment) ?? false} focused={focusedIds ? focusedIds.includes(comment.id) : focusedId === comment.id} ringed={ringId === comment.id} linked={region && hoveredId === comment.id} selectable={region} leaving={leavingIds.has(comment.id)} {scrollOnFocus} {pressKeepsPlace} onFocus={region || !unplaced(comment) ? () => onFocus?.(comment.id) : undefined} focusReply={focusReply && focusedId === comment.id} showReply={showReply && focusedId === comment.id} keepReplyVisible={keepReplyVisible && focusedId === comment.id} onReply={onReply ? reply : undefined} {onViewed} {onResolve} {onAgree} {onDecision} decisionError={decisionErrors[comment.id]} decisionErrorReference={decisionErrorReferences[comment.id]} tagColor={tagColor?.(comment) ?? null} {onMovePin} {readOnly} {reopenReachesOwner} {replyView} {onOpenThread} drawerCard {flat} autoFocusSelection={!focusedIds} hideReply={restCards && focusedId !== comment.id} inMargin={restCards} hideOrphan={documentOrder && !underTextChanged} />
			</div>
			{/each}
		{/each}
	{:else}
	{#each current as comment, index (comment.id)}{#if !underTextChanged && sectionOf(comment) !== (current[index - 1] && sectionOf(current[index - 1]))}<h3>{sectionOf(comment)}</h3>{/if}{#snippet stackedQuote()}{#if current.length > 1 && comment.anchor && !comment.orphaned && !comment.review}<CommentQuote quote={plainQuote(comment.anchor)} label={shownQuote(comment) ?? ''} />{/if}{/snippet}<CommentThread header={stackedQuote} {actionsAbove} selectedTags={tagsFor(comment.id)} kept={keptIds.has(comment.id)} bind:replyText={() => draftOf(comment.id)?.body ?? "", (text) => keptCommentDrafts.keepReply(keyOf(comment.id), text, tagsFor(comment.id))} replySelection={draftOf(comment.id)?.selection ?? null} onReplySelection={(selection) => keptCommentDrafts.select(keyOf(comment.id), selection)} replyError={draftOf(comment.id)?.error ?? ''} replyKey={keyOf(comment.id)} {comment} diagram={diagramOf?.(comment) ?? false} focused={focusedIds ? focusedIds.includes(comment.id) : focusedId === comment.id} {pressKeepsPlace} onFocus={() => onFocus?.(comment.id)} focusReply={focusReply && focusedId === comment.id} showReply={showReply && focusedId === comment.id} onReply={onReply ? reply : undefined} {onViewed} {onResolve} {onAgree} {onDecision} decisionError={decisionErrors[comment.id]} decisionErrorReference={decisionErrorReferences[comment.id]} tagColor={tagColor?.(comment) ?? null} {onMovePin} {readOnly} {replyView} {onOpenThread} drawerCard {flat} hideOrphan={documentOrder && !underTextChanged} />{/each}
	{#if resolved.length}<details><summary>Resolved · {resolved.length}</summary>{#each resolved as comment (comment.id)}<CommentThread {actionsAbove} selectedTags={tagsFor(comment.id)} kept={keptIds.has(comment.id)} bind:replyText={() => draftOf(comment.id)?.body ?? "", (text) => keptCommentDrafts.keepReply(keyOf(comment.id), text, tagsFor(comment.id))} replySelection={draftOf(comment.id)?.selection ?? null} onReplySelection={(selection) => keptCommentDrafts.select(keyOf(comment.id), selection)} replyError={draftOf(comment.id)?.error ?? ''} replyKey={keyOf(comment.id)} {comment} diagram={diagramOf?.(comment) ?? false} focused={focusedIds ? focusedIds.includes(comment.id) : focusedId === comment.id} {pressKeepsPlace} onFocus={() => onFocus?.(comment.id)} focusReply={focusReply && focusedId === comment.id} showReply={showReply && focusedId === comment.id} onReply={onReply ? reply : undefined} {onViewed} {onResolve} {onAgree} {onDecision} decisionError={decisionErrors[comment.id]} decisionErrorReference={decisionErrorReferences[comment.id]} tagColor={tagColor?.(comment) ?? null} {onMovePin} {readOnly} {reopenReachesOwner} drawerCard hideOrphan={documentOrder && !underTextChanged} />{/each}</details>{/if}
	{/if}
</div>

<style>
	.comment-jump { display: block; width: 100%; min-height: var(--space-6); padding: 0 0 0 var(--space-2); text-align: left; border: 0; border-left: 2px solid var(--border); background: none; color: var(--text-tertiary); font: inherit; font-size: var(--text-caption); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; cursor: pointer; }
	:global([data-comment-id].focused) :global(.ct) .comment-jump:not(:disabled) { border-left-color: var(--accent); }
	@media (pointer: coarse) { .comment-jump { min-height: calc(var(--space-8) - var(--space-1)); } }
	.comment-jump:disabled { color: var(--text-tertiary); cursor: default; }
	.comment-jump:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; border-radius: var(--radius-sm); }
	/* Out of sight on an unpicked margin card but still the keyboard's way to its text: it takes its row back while focused. */
	.comment-jump.rest:not(:focus-visible) { position: absolute; width: 1px; height: 1px; min-height: 0; padding: 0; border: 0; overflow: hidden; clip-path: inset(50%); }

	.list { display: flex; flex-direction: column; gap: var(--space-3); }
	.list > :global([data-comment-id]) { min-width: 0; }
	h3, summary { margin: 6px 0 2px; color: var(--text-tertiary); font-size: var(--text-footnote); font-weight: var(--fw-semibold); }
	h3:first-child { margin-top: 0; }
	.empty { margin: 0; color: var(--text-tertiary); font-size: var(--text-footnote); }
	details { display: flex; flex-direction: column; gap: 4px; }
	details > :global(.ct) { margin-top: var(--space-3); }
	summary { cursor: pointer; }
</style>
