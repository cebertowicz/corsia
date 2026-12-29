import { get } from 'svelte/store';
import { prefersReducedMotion } from '$lib/stores/viewport';
import { ms } from '$lib/popoverMotion';
import type { DocComment } from '$lib/stores/docCommentProjection';
import { pendingSuggestion } from '$lib/docCanvasComments';
import { sheetHeld, TRANSCRIPT_MOVED, type SheetMove } from '$lib/sheetClearance';

/** Anchor the list to the bottom of the row holding its entry, retaining the entry's horizontal position. */
export function listAnchorRect(entry: HTMLElement | null): DOMRect | null {
	if (!entry) return null;
	const rect = entry.getBoundingClientRect();
	const row = entry.closest('[data-document-bar-row]')?.getBoundingClientRect();
	return row ? new DOMRect(rect.left, rect.top, rect.width, Math.max(rect.bottom, row.bottom) - rect.top) : rect;
}

/** Image comments follow their tag numbers. */
export const byCommentNumber = (a: DocComment, b: DocComment) => (a.regionNumber ?? Infinity) - (b.regionNumber ?? Infinity);

/** An image drawer follows the viewer's grid track; a document drawer appears at once. */
export function imageDrawerMotion(_node: Element, { leaving }: { leaving: boolean }, isImage: boolean) {
	if (!isImage) return { duration: 0 };
	const pace = leaving ? 0.7 : 1;
	if (get(prefersReducedMotion)) return { duration: ms('--dur-tight') * pace, css: (t: number) => `opacity: ${t}` };
	return { duration: leaving ? ms('--dur-drawer') * pace : 0 };
}

/** Group eligible suggestions when at least two can be accepted together. */
export function authorsWithOpenSuggestions(comments: DocComment[]) {
	const eligible = comments.filter((comment) => pendingSuggestion(comment) && !comment.orphaned && !comment.textChanged);
	if (eligible.length < 2) return [];
	return Object.entries(eligible.reduce<Record<string, DocComment[]>>((groups, comment) => ({ ...groups, [comment.author]: [...(groups[comment.author] ?? []), comment] }), {}));
}

export const COMMENT_FILTERS = [['open', 'Open'], ['resolved', 'Resolved'], ['all', 'All']] as const;

/** Observe the canvas width so document drawers can choose the sheet layout. */
export function observeCanvasWidth(bounds: HTMLElement | null, update: (width: number) => void) {
	if (!bounds || typeof ResizeObserver === 'undefined') return;
	const read = () => update(bounds.getBoundingClientRect().width);
	read(); const observer = new ResizeObserver(read); observer.observe(bounds);
	return () => observer.disconnect();
}

/** A comment field the reader is writing in: `selector` finds the same field in another form of the surface. */
export type WritingField = { selector: string; from: Element };

/** The field `active` is, when it is one of these comments' reply fields or (`composing`) the new-comment composer; else null. */
export function writingField(active: Element | null, comments: readonly { id: string }[], composing: boolean): WritingField | null {
	if (!(active instanceof HTMLTextAreaElement)) return null;
	if (composing && active.matches('.composer textarea')) return { selector: '.composer textarea', from: active };
	const id = active.matches('.ct-input') ? active.closest('[data-thread-id]')?.getAttribute('data-thread-id') : null;
	return id && comments.some((comment) => comment.id === id) ? { selector: `[data-thread-id="${CSS.escape(id)}"] .ct-input`, from: active } : null;
}

/** The card or image thumbnail a click in the drawer landed on, if any: what may open an image over the document. */
export function clickedOpener(event: MouseEvent): Element | null {
	return event.target instanceof Element ? event.target.closest('[data-comment-id], [data-region-thumb]') : null;
}

/**
 * Where focus goes back to in the drawer once the image that `opener` opened over the document closes: the element
 * that had focus as it opened, when that is inside `opener`, or else the opener's own first control (a region card's
 * number, which shows it on the image again; a thumbnail is its own button). Null when the opener has gone.
 */
export function openerFocus(opener: Element | null, active: Element | null): HTMLElement | null {
	if (!opener?.isConnected) return null;
	if (active instanceof HTMLElement && opener.contains(active)) return active;
	const control = 'button:not(:disabled)';
	return opener.matches(control) ? opener as HTMLElement : opener.querySelector<HTMLElement>(control);
}

export function drawerKeys(element: HTMLElement, onClose: () => void) {
	function onKey(event: KeyboardEvent) {
		if (event.key !== 'Escape') return;
		event.preventDefault();
		event.stopPropagation();
		onClose();
	}
	element.addEventListener('keydown', onKey);
	return { destroy() { element.removeEventListener('keydown', onKey); } };
}

/**
 * Reports whether any element using the returned action is on screen: true when the first one mounts, false once the
 * last has left. Svelte tears an action down only after its element's outro ends, so a leaving element still counts.
 */
export function presence(report: (shown: boolean) => void) {
	let mounted = 0;
	return (_node: Element) => {
		if (mounted++ === 0) report(true);
		return { destroy() { if (--mounted === 0) report(false); } };
	};
}

/**
 * Calls `reveal` once a sheet has come up and whenever it then moves or changes size, saying which it was (`SheetMove`), in the next
 * frame so the layout it reads is current. What moved is read from the layout, never from what was pressed earlier: a reply can land
 * long after its press, on its own or from elsewhere. While the reader's drag on the grabber holds the sheet (`sheetHeld`), nothing is
 * called: the call waits until the sheet settles, then runs once against where it rests. Returns the stop; with no sheet or nothing to
 * call, there is nothing to watch.
 */
export function onSheetMoved(panel: HTMLElement | null, reveal?: (move: SheetMove) => void): () => void {
	if (!panel || !reveal) return () => {};
	const viewport = panel.ownerDocument.defaultView?.visualViewport;
	const look = () => {
		const field = panel.querySelector('textarea'), box = field?.closest<HTMLElement>('[data-reply-composer], .composer') ?? field;
		// The agents to tag open in the box, above the field: opening them is the reader's own act, as a new line is.
		const tags = box?.querySelector<HTMLElement>('.mention-region')?.offsetHeight ?? 0;
		return { height: viewport?.height ?? 0, offset: viewport?.offsetTop ?? 0, tall: panel.offsetHeight, box, written: (field?.offsetHeight ?? 0) + tags };
	};
	let frame = 0, seen: ReturnType<typeof look> | null = null, transcript = false;
	const observer = typeof ResizeObserver === 'undefined' ? undefined : new ResizeObserver(() => schedule());
	const what = (now: ReturnType<typeof look>): SheetMove => {
		if (!seen) return { cause: 'open' };
		if (now.height < seen.height) return { cause: 'rise' };
		if (now.height === seen.height && now.offset !== seen.offset) return { cause: 'shift' };
		if (now.box && now.box === seen.box && now.written > seen.written) return { cause: 'write', grew: now.written - seen.written, from: seen.tall };
		return { cause: transcript ? 'shift' : 'content' };
	};
	const place = () => {
		if (sheetHeld(panel)) return schedule();
		const now = look(), move = what(now);
		// The box being written in grows inside a sheet that holds its height, so it is watched itself.
		if (now.box !== seen?.box) { if (seen?.box) observer?.unobserve(seen.box); if (now.box) observer?.observe(now.box); }
		seen = now;
		transcript = false;
		reveal(move);
	};
	const schedule = () => { cancelAnimationFrame(frame); frame = requestAnimationFrame(place); };
	// The keyboard settling under a focused editor changes the transcript's own padding, moving the passage without the sheet moving.
	const moved = () => { transcript = true; schedule(); };
	observer?.observe(panel);
	viewport?.addEventListener('resize', schedule);
	viewport?.addEventListener('scroll', schedule);
	panel.ownerDocument.addEventListener(TRANSCRIPT_MOVED, moved);
	schedule();
	return () => {
		cancelAnimationFrame(frame);
		observer?.disconnect();
		viewport?.removeEventListener('resize', schedule);
		viewport?.removeEventListener('scroll', schedule);
		panel.ownerDocument.removeEventListener(TRANSCRIPT_MOVED, moved);
	};
}

/** Brings a card into view in the drawer's own list: smooth, or at once when asked or with reduced motion. */
export function scrollListToCard(drawer: HTMLElement | undefined, id: string, instant: boolean, candidateOrder = false) {
	const list = drawer?.querySelector<HTMLElement>('.drawer-comments');
	const card = list?.querySelector<HTMLElement>(`[data-comment-id="${id}"]`);
	if (!list || !card) return;
	const cardRect = card.getBoundingClientRect(), listRect = list.getBoundingClientRect();
	// A visible candidate stays in place when chosen; another pick can still bring an offscreen card into view.
	if (!instant && candidateOrder && cardRect.top >= listRect.top && cardRect.bottom <= listRect.bottom) return;
	const top = cardRect.top - listRect.top + list.scrollTop - 4;
	list.scrollTo({ top: Math.max(0, top), behavior: instant || get(prefersReducedMotion) ? 'instant' : 'smooth' });
}
