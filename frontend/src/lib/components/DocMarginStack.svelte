<script lang="ts" generics="T extends { id: string }">
	import { untrack, type Snippet } from 'svelte';
	import { get } from 'svelte/store';
	import { focusWhenPlaced, landingShift, PICK_MS, placeCards, revealShift, type MarginItem, type MarginLanding } from '$lib/docMarginPlacement';
	import { newestNewReply } from './comments/newMark';
	import { prefersReducedMotion } from '$lib/stores/viewport';
	import { codeMarginSource, type MarginAnchorSource, type MarginComposer } from '$lib/docMarginSource';
	/**
	 * The margin column's cards: each open thread beside its text, stacked where a cluster would overlap. A composer (a new
	 * comment, or an unsent one being edited) is a card too, level with the text it is written on: it keeps its line as a
	 * picked card does, and the cards around it make room. A `head` (the column's Accept all) is the column's first card, at its
	 * top, so a change in its height moves the cards with a fresh placement, never under it. No card goes above it, a pick included.
	 */
	let { bounds = null, source = codeMarginSource(() => bounds), pinned, selectedId, card, composer = null, head = null, focusComposer = true, landing = null }: { bounds?: HTMLElement | null; source?: MarginAnchorSource; pinned: T[]; selectedId: string | null; card: Snippet<[T]>; composer?: MarginComposer | null; head?: Snippet | null;
		/** False for a composer the layout redrew rather than one the reader opened: it leaves focus where it is. */
		focusComposer?: boolean;
		/** A card a jump just brought the reader to. It need not be the one that keeps its line: a composer does. */
		landing?: MarginLanding | null } = $props();
	/** A composer opens ready to type, as its popover does, once its card is placed, unless the reader has moved on by then; the column brings it into view, so focusing it never scrolls. */
	const takeFocus = (node: HTMLElement) => {
		let stop = () => {}, gone = false;
		const from = document.activeElement;
		if (focusComposer) queueMicrotask(() => { const field = node.querySelector<HTMLElement>('textarea, [contenteditable="true"]'); if (field && !gone) stop = focusWhenPlaced(field, from); });
		return { destroy: () => { gone = true; stop(); } };
	};
	let stackEl = $state<HTMLElement>();
	let headEl = $state<HTMLElement>();
	let tops = $state<Record<string, number>>({});
	/** The card picked last, so only a new pick (not a re-layout) is brought into view when it grows. */
	let pickedBefore: string | null = null;
	/**
	 * The picked card's height at the last placement. It outlives a re-run of the setup below (new comment objects from a
	 * refresh, another card coming or going), so a re-layout never reads as the card growing.
	 */
	let pickedHeight = -1;
	/** When the reader last put input into the picked card: typing, an Enter, a paste, a cut. */
	let inputAt = -Infinity;
	/** A card that grew this soon after the reader's own input grew from it; the field refits within a frame or two of its input. */
	const OWN_INPUT_MS = 500;
	/** What the reader does to move the text themselves. */
	const READER_MOVES = ['wheel', 'touchmove', 'pointerdown', 'keydown'];
	/** The head's place among the cards' tops; no comment has an empty id. */
	const HEAD = '';
	// One scroll. The column is drawn inside the scroller's own content (marginOnCanvas, the document's and the chat's), so the
	// cards sit beside their lines and scroll with the text natively, and the content already reaches as far as the last card.
	$effect(() => {
		if (!stackEl) return;
		const scroller = source.scroller(), column = source.column(stackEl), heading = headEl;
		if (!scroller || !column) return;
		const writing = composer, going = landing;
		const ids = [...pinned.map((comment) => comment.id), ...(writing ? [writing.id] : [])], selected = writing?.id ?? selectedId;
		// A card just picked grows by its reply field: for a moment after the pick, and while the reader is inside it, its lower end (the Send button) is kept in view by scrolling the text, which the cards ride with. Its view is the scroller's, where the reader sees the content.
		const revealUntil = selected !== null && selected !== pickedBefore ? performance.now() + PICK_MS : 0;
		if (selected !== pickedBefore) { pickedHeight = -1; inputAt = -Infinity; }
		pickedBefore = selected;
		// It reads the card's place from the placement just made, not from the card's box: `tops` is drawn after this frame's read,
		// so the box still holds the card where it sat before the pick (lower, in the stack at rest), which would scroll the text for nothing.
		// After the pick, the card's end is kept in view only when it grew from the reader's own input in it. A card that grew
		// because a reply arrived, or a re-layout, never scrolls the text: focus resting in the card (a click on its text) is
		// reading, not typing, and one who scrolled up to read a card taller than the screen is not pulled back down.
		const stack = stackEl;
		const pickedCard = () => (selected ? stack.querySelector<HTMLElement>(`[data-margin-card="${selected}"]`) : null);
		const onInput = (event: Event) => { if (event.target instanceof Node && pickedCard()?.contains(event.target)) inputAt = performance.now(); };
		stack.addEventListener('input', onInput);
		// A landing goes to its card's new reply on every placement in its time, so a card that grows, or makes room for a composer,
		// is followed until it settles. The reader's own move ends it.
		const land = (placed: Record<string, number>, columnTop: number): boolean => {
			const el = going && performance.now() < going.until ? stack.querySelector<HTMLElement>(`[data-margin-card="${going.id}"]`) : null;
			if (!going || !el || placed[going.id] === undefined) return false;
			const top = columnTop + placed[going.id], reply = newestNewReply(el);
			const shift = landingShift({ top, bottom: top + el.offsetHeight }, source.view?.() ?? scroller.getBoundingClientRect(),
				reply && { top: top + reply.getBoundingClientRect().top - el.getBoundingClientRect().top });
			if (Math.abs(shift) > 0.5) scroller.scrollTop += shift;
			return true;
		};
		const endLanding = () => { if (going) going.until = 0; };
		if (going) for (const move of READER_MOVES) scroller.addEventListener(move, endLanding, { passive: true });
		const reveal = (placed: Record<string, number>, columnTop: number, landed: boolean) => {
			const el = pickedCard();
			const top = selected ? placed[selected] : undefined, typing = !!el?.contains(document.activeElement);
			const grew = el !== null && el.offsetHeight !== pickedHeight;
			pickedHeight = el?.offsetHeight ?? -1;
			const ownInput = typing && performance.now() - inputAt < OWN_INPUT_MS;
			if (landed || !el || !(performance.now() < revealUntil || (grew && ownInput))) return;
			// While the reader types in it, the box follows each keystroke at once (a smooth scroll would trail the caret); a card with
			// no placement yet is read from its box. Once placed, the placement and the box agree, except on the pick's own frame.
			const bottom = top === undefined ? (typing ? el.getBoundingClientRect().bottom : undefined) : columnTop + top + el.offsetHeight;
			if (bottom === undefined) return;
			const shift = revealShift({ bottom }, source.view?.() ?? scroller.getBoundingClientRect());
			if (shift) scroller.scrollBy?.({ top: shift, behavior: typing || get(prefersReducedMotion) ? 'auto' : 'smooth' });
		};
		let frame = 0;
		const read = () => {
			// A column not yet drawn on its canvas has no box, so its top would read 0 and every card would be placed off by the
			// scroll; nothing is placed (or shown) until it has one, which its resize then reports.
			if (!column.getClientRects().length) return;
			const columnTop = column.getBoundingClientRect().top;
			const items: MarginItem[] = [], loose: MarginItem[] = [];
			for (const id of ids) {
				const at = id === writing?.id ? writing.anchor()?.top : source.anchor(id)?.getBoundingClientRect().top;
				const card = stackEl!.querySelector<HTMLElement>(`[data-margin-card="${id}"]`);
				if (at !== undefined && card) {
					items.push({ id, y: Math.max(0, at - columnTop), h: card.offsetHeight });
				} else if (card) loose.push({ id, y: 0, h: card.offsetHeight });
			}
			// A thread with no line at all (its text and its place both gone) sits after the last card that has one.
			const tail = items.reduce((most, item) => Math.max(most, item.y), 0);
			items.push(...loose.map((item) => ({ ...item, y: tail })));
			items.sort((a, b) => a.y - b.y);
			if (heading) items.unshift({ id: HEAD, y: 0, h: heading.offsetHeight });
			const next = placeCards(items, selected);
			if (Object.keys(next).length !== Object.keys(tops).length || Object.entries(next).some(([id, top]) => Math.abs((tops[id] ?? 1e9) - top) > 0.5)) tops = next;
			reveal(next, columnTop, land(next, columnTop));
		};
		// Placement is read once per frame only after something that moves a line or a card: the text or its commented lines change, or the
		// scroller, column or a card resizes. Scrolling moves every line and card together, so it needs nothing.
		const schedule = () => { if (!frame) frame = requestAnimationFrame(() => { frame = 0; read(); }); };
		const sizes = new ResizeObserver(schedule), sized = new WeakSet<Element>();
		const size = (el: Element) => { if (!sized.has(el)) { sized.add(el); sizes.observe(el); } };
		// A node that comes or goes after setup (a page of older rows, a new message) is watched for resize from then on, or let go.
		const mutations = new MutationObserver((records) => {
			// The cards' own changes (typing in one) move no line; a card that grows is a resize, watched below. A column drawn
			// inside the scroller it watches (the chat's) would otherwise re-place every card on every key.
			records = records.filter((record) => !stackEl!.contains(record.target));
			if (!records.length) return;
			for (const record of records) for (const node of record.removedNodes) if (node instanceof Element && sized.delete(node)) sizes.unobserve(node);
			if (records.some((record) => record.addedNodes.length)) source.resized().forEach(size);
			schedule();
		});
		for (const el of source.moved()) mutations.observe(el, { subtree: true, childList: true, attributes: true, characterData: true });
		for (const el of [scroller, column, ...(heading ? [heading] : []), ...source.resized(), ...stackEl.querySelectorAll('[data-margin-card]')]) size(el);
		// Untracked: read() both reads and writes `tops`, which would otherwise rerun this setup on every placement it makes.
		untrack(read);
		return () => { cancelAnimationFrame(frame); mutations.disconnect(); sizes.disconnect(); stack.removeEventListener('input', onInput); for (const move of READER_MOVES) scroller.removeEventListener(move, endLanding); };
	});
</script>

<div class="margin-stack" bind:this={stackEl}>{#if head}<div class="margin-card margin-head placed" data-margin-head bind:this={headEl} style:top="{tops[HEAD] ?? 0}px">{@render head()}</div>{/if}{#each pinned as comment (comment.id)}<div class="margin-card" class:placed={tops[comment.id] !== undefined} data-margin-card={comment.id} data-comment-card style:top="{tops[comment.id] ?? 0}px">{@render card(comment)}</div>{/each}{#if composer}<div class="margin-card margin-composer" class:placed={tops[composer.id] !== undefined} data-margin-card={composer.id} data-comment-card style:top="{tops[composer.id] ?? 0}px" use:takeFocus>{@render composer.body()}</div>{/if}</div>

<style>
	/* The cards take the Frosted card role through these tokens, which the thread card reads; their corners are the comment popover's. A negative spread keeps each card's lift below it, not spread sideways over its neighbour or the text. */
	.margin-stack { --ct-bg: var(--glass-thin); --ct-border: var(--border); --ct-radius: var(--radius); --ct-shadow: var(--glass-rim), 0 10px 14px -10px color-mix(in srgb, black 22%, transparent); position: absolute; top: 0; left: 0; right: 0; }
	/* A composer, and the head's Accept all, are drawn as cards, in the same frame. */
	.margin-composer, .margin-head { background: var(--ct-bg); border: 1px solid var(--ct-border); border-radius: var(--ct-radius); box-shadow: var(--ct-shadow); padding: var(--space-2) calc(var(--space-2) + var(--space-1) / 2); }
	.margin-card { position: absolute; left: 0; right: 0; visibility: hidden; }
	.margin-card.placed { visibility: visible; }
</style>
