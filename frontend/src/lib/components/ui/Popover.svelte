<script module lang="ts">
	/** What a popover is anchored to: a rect, an element, or a reading of where the anchor is drawn now. */
	export type Anchor = DOMRect | HTMLElement | (() => DOMRect | null) | null;
	/** Fired on `window` when an anchor's text may have moved without a scroll or resize (an edit, or lines drawn after a scroll). */
	export const ANCHOR_MOVED = 'popover-anchor-moved';
	/** Where an anchor is drawn now. */
	export const anchorRect = (value: Anchor) => typeof value === 'function' ? value() : value instanceof HTMLElement ? value.getBoundingClientRect() : value;
</script>

<script lang="ts">
	import { tick } from 'svelte';
	import { portal } from '$lib/actions/portal';
	import { menuPop } from '$lib/popoverMotion';
	let { anchor, open, onClose, onClosed = () => {}, restoreFocus, placement = 'right', fill = false, width: cardWidth, onPlace, bounds = null, avoidRect, clearAnchor = false, initialFocus, takeFocus = true, surfaceRole = 'dialog', ariaLabel, sideKey, keepOpenOnPointer, covered = false, children }: {
		anchor: Anchor;
		open: boolean;
		onClose: () => void;
		onClosed?: () => void;
		restoreFocus?: () => void;
		placement?: 'right' | 'bottom' | 'bottom-end' | 'pointer';
		/** Make the content a column bounded by the popover, so one child can shrink and scroll while the rest stay in view. */
		fill?: boolean;
		/** A CSS width for a card that should span the column of text it covers, instead of the default card width. */
		width?: string;
		/** Called with the card each time it has been placed, so an owner can measure where it landed. */
		onPlace?: (card: HTMLElement) => void;
		/** Keep the surface inside this element or live rectangle instead of anywhere in the window. */
		bounds?: Anchor;
		/** A live rectangle the card should clear vertically: always for a `bottom` placement, otherwise when it cannot fit beside its anchor. With `clearAnchor`, only a new comment's box at the canvas's foot clears it. */
		avoidRect?: () => DOMRect | null;
		/** Keep a thread's anchor visible while its contents grow. */
		clearAnchor?: boolean;
		/** A selector for what takes focus on open, when present; otherwise the first focusable element does. */
		initialFocus?: string;
		/** False leaves the focus where it is on open, for a card that opens beside text the person is editing. */
		takeFocus?: boolean;
		/** Omit the wrapper role when a child supplies the popup's semantic role, such as a listbox. */
		surfaceRole?: 'dialog' | null;
		/** The dialog's accessible name, for a surface whose content does not name itself. */
		ariaLabel?: string;
		/** What the surface is about, when that outlives the `anchor` value. A surface keeps its side until it closes, a scroll or resize moves the anchor, or this changes. */
		sideKey?: unknown;
		/** A related control that can be used without dismissing this surface. */
		keepOpenOnPointer?: (target: EventTarget | null) => boolean;
		/** Covered by what it opened (an image viewer): it keeps its place and scroll, out of sight and reach, and leaves that surface's clicks and keys alone until uncovered. */
		covered?: boolean;
		children: import('svelte').Snippet;
	} = $props();
	let surface = $state<HTMLElement>();
	let opener = $state<HTMLElement | null>(null);
	let style = $state('left: 12px; top: 12px;');
	/** A live anchor whose text is not drawn, or is scrolled out of the area, hides its surface; it returns when the text does. Other activity leaves a surface holding focus in place, clamped into the area. */
	let hidden = $state(true);
	type Side = 'left' | 'right' | 'above' | 'below' | 'avoid-above' | 'avoid-below';
	let rememberedSide: Side | null = null;
	let rememberedPointer: { right: boolean; below: boolean } | null = null;
	let rememberedKey: unknown;
	/** How far above the canvas's foot a new comment's box has been raised to clear `avoidRect`; held while open, so the box doesn't drop when that control goes. */
	let raised = 0;
	let anchorSeen: DOMRect | null | undefined;
	let lastScrollInput = 0;
	/** The area the surface may occupy: the viewport, or the part of `bounds` inside it. */
	function region() {
		const edge = anchorRect(bounds);
		const viewport = window.visualViewport;
		const top = viewport?.offsetTop ?? 0;
		const bottom = top + (viewport?.height ?? window.innerHeight);
		return {
			left: Math.max(0, edge?.left ?? 0), top: Math.max(top, edge?.top ?? top),
			right: Math.min(window.innerWidth, edge?.right ?? window.innerWidth), bottom: Math.min(bottom, edge?.bottom ?? bottom),
		};
	}
	function position(event?: Event) {
		const rect = anchorRect(anchor);
		const live = typeof anchor === 'function';
		if (!surface || covered) return;
		// A scroll inside the card or in another pane left the anchor where it was, so there is nothing to answer.
		if (event?.type === 'scroll' && event.target !== window.visualViewport && rect?.top === anchorSeen?.top && rect?.left === anchorSeen?.left) return;
		anchorSeen = rect;
		const active = document.activeElement;
		const typing = !!active && surface.contains(active) && active.matches('textarea, input, [contenteditable]:not([contenteditable="false"])');
		// While the person types in the card, a scroll counts as theirs only when a wheel or touch drove it; the document moving under them (an edit above, lines drawn) leaves the card in place.
		const moved = (event?.type === 'resize' && !typing) || (event?.type === 'scroll' && (!typing || performance.now() - lastScrollInput < 500));
		// Keep an active editor visible through viewport changes; a deliberate scroll can still hide it.
		// Once hidden it holds no focus, though the browser takes the focus out a moment later: a placement in between must not show it again.
		const engaged = !moved && !hidden && active !== surface && surface.contains(active);
		if (!rect) { if (live && !engaged) hidden = true; return; }
		const area = region();
		if (!engaged && (rect.bottom < area.top || rect.top > area.bottom || rect.right < area.left || rect.left > area.right)) {
			if (live) hidden = true; else dismiss();
			return;
		}
		hidden = false;
		// Measure the natural size: a width cap from an earlier placement must not shrink what a roomier one may use.
		const capped = surface.style.maxWidth;
		const heightCap = surface.style.maxHeight;
		const scrolled = surface.scrollTop;
		const padded = surface.style.paddingBlock;
		surface.style.maxWidth = '';
		surface.style.maxHeight = '';
		surface.style.paddingBlock = '';
		// Layout dimensions are unaffected by the entrance scale; a transformed rect would permanently shrink the width cap.
		const naturalWidth = surface.offsetWidth;
		const naturalHeight = surface.offsetHeight;
		// A new comment's box is all composer, and its field scrolls inside it: the least it needs is itself without the rows that field can give up.
		const field = clearAnchor ? surface.querySelector<HTMLElement>('[data-composer-field]') : null;
		const least = field ? naturalHeight - Math.max(0, field.offsetHeight - (parseFloat(getComputedStyle(field).minHeight) || 0)) : 0;
		// Shorter still, its quote goes too; below this the field or a button would be cut.
		const floor = least - (field ? surface.querySelector<HTMLElement>('[data-composer-quote]')?.offsetHeight ?? 0 : 0);
		const inset = field ? parseFloat(getComputedStyle(surface).paddingTop) || 0 : 0;
		surface.style.maxWidth = capped;
		surface.style.maxHeight = heightCap;
		surface.style.paddingBlock = padded;
		// Measuring at full height clamps the card's own scroll to 0; put it back so a caret scrolled into view stays there.
		surface.scrollTop = scrolled;
		const gap = 8;
		const width = Math.min(naturalWidth, area.right - area.left - 2 * gap);
		const height = Math.min(naturalHeight, area.bottom - area.top - 2 * gap);
		const avoided = avoidRect?.();
		const under = placement === 'bottom-end' || (placement === 'bottom' && rect.left + width > area.right - gap) ? rect.right - width : rect.left;
		// A card placed below or above its anchor clears the avoided rectangle on that side too.
		const vertical = placement === 'bottom' || placement === 'bottom-end';
		const span = vertical && avoided && !clearAnchor ? { top: Math.min(rect.top, avoided.top), bottom: Math.max(rect.bottom, avoided.bottom) } : rect;
		const spots: Record<Side, [number, number]> = {
			below: [under, span.bottom + gap],
			above: [under, span.top - height - gap],
			right: [rect.right + gap, rect.top],
			left: [rect.left - width - gap, rect.top],
			'avoid-below': [under, (avoided?.bottom ?? rect.bottom) + gap],
			'avoid-above': [under, (avoided?.top ?? rect.top) - height - gap],
		};
		// The side holds until the person moves the anchor: growing while they type clamps the surface rather than flipping it away from where they are looking.
		const key = sideKey ?? anchor;
		if (key !== rememberedKey || moved) { rememberedKey = key; rememberedSide = null; rememberedPointer = null; }
		// Clamping an editor whose anchor has scrolled out would cap it at zero height, taking Send with it: leave that surface to the placement below,
		// which keeps it inside the canvas. A canvas too short for a new comment's box would cut it there, so that box takes the rule here, with no room beside its passage.
		const away = engaged && (rect.bottom < area.top || rect.top > area.bottom);
		if (clearAnchor && (!away || area.bottom - area.top - 2 * gap < least) && (placement === 'pointer' || placement === 'bottom' || placement === 'bottom-end' || (rect.right + gap + width > area.right - gap && rect.left - gap - width < area.left + gap))) {
			const above = away ? 0 : Math.max(0, rect.top - area.top - 2 * gap);
			const below = away ? 0 : Math.max(0, area.bottom - rect.bottom - 2 * gap);
			// A card opened at a click keeps the pointer rule: below the line whenever it fits there.
			rememberedSide ??= (placement === 'pointer' && height <= below) || below >= above ? 'below' : 'above';
			const room = rememberedSide === 'above' ? above : below;
			// A composer being typed in keeps its own height: the anchor can move while the person types, and a band
			// shorter than the composer clips the field and Send out of the card. The discussion above it scrolls with
			// the card, so the composer alone is that floor; only when the band by the anchor is shorter does the card
			// take the tallest band the canvas has, bottom-pinned.
			const pinned = engaged ? surface.querySelector<HTMLElement>('[data-reply-composer]') : null;
			const need = pinned ? pinned.getBoundingClientRect().height + gap : 0;
			const band = area.bottom - area.top - 2 * gap;
			// A new comment's box holds from the moment it opens, focused or not. A passage that fills the canvas leaves no room
			// beside it, so the box covers the passage's end instead: at the canvas's foot, above `avoidRect` while it fits there.
			// A canvas too short for its field and buttons is the one case where it reaches past the canvas: down over what is under
			// it, never up over the header, and never out of the window. When even that is short, its own padding gives first,
			// down to 4 px (--space-1, the smallest step between a surface and what it holds), then the space around it; below that it scrolls.
			// Short by no more than the padding under its buttons, it stays beside the passage and that padding gives.
			const give = field ? Math.max(0, least - room) : 0;
			if (give > inset) {
				if (avoided) raised = Math.max(raised, area.bottom - avoided.top);
				const foot = area.bottom - (band - raised >= floor ? raised : 0) - gap;
				const view = window.visualViewport, windowBottom = (view?.offsetTop ?? 0) + (view?.height ?? window.innerHeight);
				const reach = windowBottom - area.top;
				const trim = Math.max(0, Math.min(inset - 4, (floor + 2 * gap - reach) / 2));
				const edge = Math.max(0, Math.min(gap, (reach - floor + 2 * trim) / 2));
				const cap = Math.max(Math.min(floor - 2 * trim, reach), foot - area.top - gap);
				const left = Math.max(area.left + gap, Math.min(under, area.right - width - gap));
				const shown = Math.min(naturalHeight - 2 * trim, cap);
				const top = Math.max(area.top + edge, Math.min(windowBottom - edge - shown, foot - shown));
				style = `left: ${left}px; top: ${top}px; max-width: ${width}px; max-height: min(70vh, 620px, ${cap}px);${trim ? ` padding-block: ${inset - trim}px;` : ''}`;
				if (onPlace) void tick().then(() => requestAnimationFrame(() => { if (surface) onPlace(surface); }));
				return;
			}
			if (pinned && need > room && band > need) {
				const cap = Math.max(need, height);
				const fittedHeight = Math.min(naturalHeight, cap);
				const top = Math.max(area.top + gap, area.bottom - gap - fittedHeight);
				const left = Math.max(area.left + gap, Math.min(under, area.right - width - gap));
				style = `left: ${left}px; top: ${top}px; max-width: ${width}px; max-height: ${cap}px;`;
				if (onPlace) void tick().then(() => requestAnimationFrame(() => { if (surface) onPlace(surface); }));
				return;
			}
			const fittedHeight = Math.min(height, room);
			const top = rememberedSide === 'above' ? rect.top - gap - fittedHeight : rect.bottom + gap;
			const left = Math.max(area.left + gap, Math.min(under, area.right - width - gap));
			style = `left: ${left}px; top: ${top}px; max-width: ${width}px; max-height: min(70vh, 620px, ${room}px);${give ? ` padding-block: ${inset}px ${inset - give}px;` : ''}`;
			if (onPlace) void tick().then(() => requestAnimationFrame(() => { if (surface) onPlace(surface); }));
			return;
		}
		if (placement === 'pointer') {
			// Opened by a click: `rect` is the clicked line's box at the pointer's x. The card's top sits `--space-1` under that box (the line's own half-leading, so no glyph of the next line peeks out) and to the pointer's right; near the right edge it flips left, near the bottom it flips above the line.
			const reach = 12, drop = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--space-1')) || 4;
			rememberedPointer ??= { right: rect.right + reach + width <= area.right - gap, below: rect.bottom + drop + height <= area.bottom - gap };
			const beside = rememberedPointer.right ? rect.right + reach : rect.left - reach - width;
			const down = rememberedPointer.below ? rect.bottom + drop : rect.top - drop - height;
			const top = Math.max(area.top + gap, Math.min(down, area.bottom - height - gap));
			style = `left: ${Math.max(area.left + gap, Math.min(beside, area.right - width - gap))}px; top: ${top}px; max-width: ${width}px; max-height: min(70vh, 620px, ${Math.max(0, area.bottom - top - gap)}px);`;
			if (onPlace) void tick().then(() => requestAnimationFrame(() => { if (surface) onPlace(surface); }));
			return;
		}
		const overflowsBelow = span.bottom + gap + height > area.bottom - gap;
		const fitsAbove = span.top - gap - height >= area.top + gap;
		let side: Side = 'below';
		if (placement === 'bottom' || placement === 'bottom-end') {
			// Below the anchor when it fits; otherwise above it.
			if (overflowsBelow && fitsAbove) side = 'above';
		} else if (rect.right + gap + width <= area.right - gap) {
			// Beside the anchor, never over it.
			side = 'right';
		} else if (rect.left - gap - width >= area.left + gap) {
			side = 'left';
		} else if (avoided && avoided.bottom + gap + height <= area.bottom - gap) {
			// For an image region, use empty canvas below the image before covering another tag.
			side = 'avoid-below';
		} else if (avoided && avoided.top - gap - height >= area.top + gap) {
			// When the lower canvas is full, use the empty canvas above the image instead.
			side = 'avoid-above';
		} else if (overflowsBelow && fitsAbove) {
			// No room beside or outside the avoided rectangle: above the anchor. Otherwise it stays below it, clamped into the canvas.
			side = 'above';
		}
		rememberedSide ??= side;
		let [left, top] = spots[rememberedSide];
		top = Math.max(area.top + gap, Math.min(top, area.bottom - height - gap));
		left = Math.max(area.left + gap, Math.min(left, area.right - width - gap));
		style = `left: ${left}px; top: ${top}px; max-width: ${width}px; max-height: min(70vh, 620px, ${Math.max(0, area.bottom - top - gap)}px);`;
		// The style lands on the card in the frame after it is set: the owner measures it then.
		if (onPlace) void tick().then(() => requestAnimationFrame(() => { if (surface) onPlace(surface); }));
	}
	$effect(() => {
		if (!open) { rememberedSide = null; rememberedPointer = null; raised = 0; return; }
		window.addEventListener(ANCHOR_MOVED, position);
		const viewport = window.visualViewport;
		viewport?.addEventListener('resize', position);
		viewport?.addEventListener('scroll', position);
		return () => { window.removeEventListener(ANCHOR_MOVED, position); viewport?.removeEventListener('resize', position); viewport?.removeEventListener('scroll', position); };
	});
	$effect(() => {
		if (!open) return;
		hidden = true;
		let cancelled = false;
		opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
		void tick().then(async () => {
			if (cancelled) return;
			position();
			await tick(); // Apply placement and visibility before moving focus into the card.
			if (cancelled || !open || hidden || !takeFocus) return;
			const preferred = initialFocus ? surface?.querySelector<HTMLElement>(initialFocus) : null;
			(preferred ?? surface?.querySelector<HTMLElement>('button, input, textarea, select, [tabindex]:not([tabindex="-1"])'))?.focus();
		});
		return () => { cancelled = true; };
	});
	// Content growing inside the card (a reply being typed) clamps it again, so its foot and Send stay on screen.
	$effect(() => {
		if (!open || !surface) return;
		const observer = new ResizeObserver(() => position());
		observer.observe(surface);
		// A card already at its height cap keeps its own size while its content grows, so the content is watched too,
		// and so is content swapped in while the card stays open (an image draft that becomes its thread).
		for (const child of surface.children) observer.observe(child);
		const swaps = new MutationObserver((records) => {
			for (const record of records) {
				for (const node of record.removedNodes) if (node instanceof Element) observer.unobserve(node);
				for (const node of record.addedNodes) if (node instanceof Element) observer.observe(node);
			}
			position();
		});
		swaps.observe(surface, { childList: true });
		return () => { swaps.disconnect(); observer.disconnect(); };
	});
	// A new anchor (a card that stops following its text) is placed at once, not at the next scroll or edit.
	$effect(() => {
		void anchor;
		void sideKey;
		void covered;
		if (open) void tick().then(() => position());
	});
	function onScrollInput(event: Event) { if (!(event.target instanceof Node && surface?.contains(event.target))) lastScrollInput = performance.now(); }
	function dismiss() { onClose(); if (restoreFocus) restoreFocus(); else opener?.focus(); }
	function onPointer(event: PointerEvent) { if (open && !covered && surface && event.target instanceof Node && !surface.contains(event.target) && !keepOpenOnPointer?.(event.target)) dismiss(); }
	function onKey(event: KeyboardEvent) { if (open && !covered && event.key === 'Escape') { event.stopPropagation(); dismiss(); } }
</script>

<svelte:window onpointerdown={onPointer} onkeydown={onKey} onresize={position} onscrollcapture={position} onwheelcapture={onScrollInput} ontouchmovecapture={onScrollInput} />

{#if open}
	<!-- Portaled to `document.body` so no pane clips it or paints over it; `bounds` still keeps it on its canvas.
	     Focusable (tabindex -1) so a press on its own text leaves the focus on the card, where its Escape answers the key, not the page beneath.
	     Clipping keeps it measurable before it is placed without inherited visibility transitions delaying focus; covered, it is hidden outright. -->
	<div class="popover" class:fill data-popover use:portal in:menuPop|global out:menuPop onoutroend={onClosed} onkeydown={onKey} tabindex="-1" bind:this={surface} style={`${cardWidth ? `width: ${cardWidth}; ` : ''}${style}${hidden ? ' clip-path: inset(100%);' : ''}${covered ? ' visibility: hidden;' : ''}`} role={surfaceRole ?? undefined} aria-label={ariaLabel} aria-hidden={hidden || covered || undefined} inert={hidden || covered}>{@render children()}</div>
{/if}

<style>
	.popover { position: fixed; z-index: 45; box-sizing: border-box; width: min(380px, calc(100vw - 24px)); max-height: min(70vh, 620px); overflow: auto; padding: 12px; border: 1px solid var(--border-subtle); border-radius: var(--radius); background: var(--bg-elevated); box-shadow: var(--glass-elevation-2); }
	/* Placement and clipping update immediately; menuPop owns the entrance and exit. */
	.popover { transition-property: none; }
	.popover.fill { display: flex; flex-direction: column; overflow: auto; }
	/* The card takes focus only to keep it off the page beneath; the control inside it shows the focus. */
	.popover:focus { outline: none; }
</style>
