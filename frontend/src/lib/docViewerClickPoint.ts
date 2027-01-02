import { get } from 'svelte/store';
import { isMobile } from '$lib/stores/viewport';
import { keptWhole } from '$lib/sheetClearance';
import { ADDED } from '$lib/cm/widget-blocks';
import type { createCommentSurfaceState } from '$lib/docCommentSurfaceState.svelte';
import type { createCommentScrollTarget } from '$lib/docViewerScrollTarget.svelte';

const INSERT = '.cm-suggestion-insert';

/**
 * The line box under the click: the text rect at the click's height, widened by the line's half-leading. A margin marker's own box stands in
 * for its line. Suggested words are drawn from an attribute, so they have no text to measure: their own boxes are their lines. A suggested
 * row is pressed anywhere on it, so where it has no words its line is one line's height at the pointer.
 */
function clickedLine(target: Node, y: number): { top: number; bottom: number } | null {
	const el = target instanceof Element ? target : target.parentElement;
	const marker = el?.closest('.cm-comment-marker');
	if (marker) { const box = marker.getBoundingClientRect(); return { top: box.top, bottom: box.bottom }; }
	if (!el) return null;
	const range = document.createRange();
	range.selectNodeContents(el);
	const text = [...(el.matches(INSERT) ? el : range).getClientRects()].filter((rect) => rect.height > 0 && rect.top <= y + 1 && rect.bottom >= y - 1).sort((a, b) => a.height - b.height)[0];
	const lineHeight = parseFloat(getComputedStyle(el).lineHeight) || 0;
	if (!text) return el.closest(`.${ADDED}`) ? { top: y - lineHeight / 2, bottom: y + lineHeight / 2 } : null;
	const leading = Math.max(0, (lineHeight - text.height) / 2);
	return { top: text.top - leading, bottom: text.bottom + leading };
}

// A click in the text or on a margin marker opens its card at the pointer, and scrolls nothing (every width but a phone's, which keeps its sheet).
const clicked = (click: MouseEvent | undefined, live: () => DOMRect | null) => get(isMobile) ? null : clickAnchor(click, live);

/** Opens a comment's card, or a margin marker's cards: at the click that asked for them, else beside their text, scrolled to. */
export function createCommentOpeners(ui: ReturnType<typeof createCommentSurfaceState>, scroll: ReturnType<typeof createCommentScrollTarget>) {
	return {
		comment(id: string, anchor: () => DOMRect | null, viaSuggestion?: boolean, click?: MouseEvent) {
			const point = clicked(click, anchor);
			// A click or tap on the highlight reads the thread; a caret moved in by keys comes with no click and reads nothing.
			if (!ui.focusComment(id, point ?? anchor, viaSuggestion, !!point, !!click)) return;
			if (point) scroll.stay(id); else scroll.toComment(id, false, 'navigation');
		},
		markers(ids: string[], opener: HTMLElement, reading?: () => DOMRect | null, click?: MouseEvent, fromText = false) {
			const point = clicked(click, reading ?? (() => (opener.isConnected ? opener.getBoundingClientRect() : null)));
			if (point) scroll.stay(ids[0]); else if (ids.length === 1) scroll.toComment(ids[0], false, 'navigation');
			ui.focusMarker(ids, opener, point ?? reading, !!point, fromText);
		},
	};
}

/**
 * The box a card opened by `click` sits against: the whole highlight at the pointer's x when it is up to three lines tall (`keptWhole`), else
 * the clicked line at the pointer's x. Null when no click opened it, for a
 * keyboard press on a button (a click with no pointer, `detail` 0), so the card opens beside the comment's text as before.
 * The box keeps its offset from `live` (the comment's own box), so the card follows its text as it scrolls or moves and
 * hides when `live` does.
 */
export function clickAnchor(click: MouseEvent | undefined, live: () => DOMRect | null): (() => DOMRect | null) | null {
	if (!click || click.detail === 0 || !(click.target instanceof Node)) return null;
	const line = clickedLine(click.target, click.clientY);
	const from = live();
	// A highlight of up to three lines is one thing to keep clear: the card sits against all of it, not only the pressed line (as the phone sheet keeps up to three lines above itself).
	// In a table the comment's own box is the table, so pressed suggested words count as the row they make, or as themselves inside a cell.
	const el = click.target instanceof Element ? click.target : click.target.parentElement;
	// The row is measured by its tallest words: the padding of its cells is not a line of text.
	const row = el?.closest(`.${ADDED}`), own = el?.closest(INSERT);
	const words = Math.max(0, ...[...(row?.querySelectorAll(INSERT) ?? (own ? [own] : []))].map((span) => span.getBoundingClientRect().height));
	const boxes = [{ box: from, height: from?.height ?? 0 }, { box: (row ?? own)?.getBoundingClientRect(), height: words }];
	const whole = line && !el?.closest('.cm-comment-marker')
		? boxes.find(({ box, height }) => box && box.top <= line.bottom && box.bottom >= line.top && keptWhole(height, line.bottom - line.top))?.box : null;
	const top = whole ? Math.min(line!.top, whole.top) : line?.top ?? click.clientY;
	const bottom = whole ? Math.max(line!.bottom, whole.bottom) : line?.bottom ?? click.clientY;
	const rect = new DOMRect(click.clientX, top, 0, bottom - top);
	if (!from) return () => rect;
	return () => {
		const now = live();
		return now && new DOMRect(rect.x + now.left - from.left, rect.y + now.top - from.top, 0, rect.height);
	};
}
