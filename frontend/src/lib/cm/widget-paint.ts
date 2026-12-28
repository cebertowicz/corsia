import { addedLines, drawAddedLines } from './widget-added-rows';
import { ADDED, cellLookup } from './widget-blocks';
import { clean, intersectsCell, occurrences, tableCells, type CellSpan } from './widget-cells';
import { CELL_EDITOR } from './widget-cell-state';
import { colourStyle } from './suggestion-marks';

/** An open suggestion drawn inside a table cell: the quote struck through, the insert after it, as in body text. */
export interface CellSuggestion { insert: string; color: string; busy?: boolean }
export interface Mark { from: number; to: number; id: string; kind: 'placed' | 'focused' | 'pending'; suggestion?: CellSuggestion; region?: boolean; /** The thread is unread: its highlight is drawn with the unread look (`commentAnchors.css`). */ unread?: boolean }

const CLASSES = ['cm-suggestion-del', 'cm-suggestion-focus', 'cm-comment-anchor', 'cm-comment-focused', 'cm-comment-pending', 'cm-comment-block', 'cm-comment-block-focused', 'cm-comment-block-pending'];

const PAINTED = [...CLASSES.map((name) => `.${name}`), '[data-comment-ids]'].join(',');

/** Every comment drawn on an element, in the order they were painted. A pending document mark has no comment to open, so it adds none; chat opts its queued comments in through `wrapRange`. */
export function addCommentId(el: HTMLElement, mark: Mark) {
	if (mark.kind === 'pending') return;
	const ids = (el.dataset.commentIds ?? '').split(',').filter(Boolean);
	if (!ids.includes(mark.id)) el.dataset.commentIds = [...ids, mark.id].join(',');
}

/** The comments drawn at a click inside a widget: the element it landed on and every painted element around it, up to the widget. */
export function commentIdsAt(widget: HTMLElement, target: Element): string[] {
	const ids: string[] = [];
	for (let el: Element | null = target; el; el = el === widget ? null : el.parentElement) {
		for (const id of (el as HTMLElement).dataset?.commentIds?.split(',') ?? []) if (id && !ids.includes(id)) ids.push(id);
	}
	return ids;
}

/** Whether `el` is inside an open cell's editor, whose marks are its own decorations (`widget-cell-comment.ts`), never painted. */
const inCellEditor = (el: Element) => !!el.closest(CELL_EDITOR);

export function unpaint(el: HTMLElement) {
	for (const added of el.querySelectorAll(`.${ADDED}`)) added.remove();
	for (const insert of el.querySelectorAll<HTMLElement>('span.cm-suggestion-insert')) if (!inCellEditor(insert)) insert.remove();
	const unwrapped = new Set<Node>();
	for (const wrap of el.querySelectorAll<HTMLElement>('span.cm-comment-wrap')) {
		if (inCellEditor(wrap) || !wrap.parentNode) continue;
		unwrapped.add(wrap.parentNode);
		wrap.replaceWith(...wrap.childNodes);
	}
	for (const marked of [el, ...el.querySelectorAll<HTMLElement>(PAINTED)]) {
		if (marked !== el && inCellEditor(marked)) continue;
		marked.classList.remove(...CLASSES);
		if (marked.classList.length === 0) marked.removeAttribute('class');
		marked.removeAttribute('data-comment-ids');
		marked.removeAttribute('data-unread');
		if (marked.dataset.commentAria) { marked.removeAttribute('aria-label'); marked.removeAttribute('role'); marked.removeAttribute('data-comment-aria'); }
	}
	for (const parent of unwrapped) parent.normalize();
}

/** A point as the count of text characters before it in `el`. */
function textOffset(el: HTMLElement, node: Node, offset: number): number {
	const before = document.createRange();
	before.setStart(el, 0);
	before.setEnd(node, offset);
	return before.toString().length;
}

/** The point `at` characters into `el`; between two text nodes, a start belongs to the later one and an end to the earlier. */
function textPoint(el: HTMLElement, at: number, start: boolean): { node: Node; offset: number } {
	const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
	let seen = 0, last: Text | null = null;
	for (let node = walker.nextNode() as Text | null; node; node = walker.nextNode() as Text | null) {
		if (start ? at < seen + node.data.length : at <= seen + node.data.length) return { node, offset: at - seen };
		seen += node.data.length;
		last = node;
	}
	return last ? { node: last, offset: last.data.length } : { node: el, offset: el.childNodes.length };
}

/**
 * Runs `repaint` on a widget without losing the browser's selection inside it. Wrapping and unwrapping text removes the
 * nodes a selection sits on, which collapses it; painting never changes the text, so the same characters are selected again.
 */
export function keepingSelection(el: HTMLElement, repaint: () => void) {
	const selection = document.getSelection();
	const { anchorNode, anchorOffset, focusNode, focusOffset } = selection ?? {};
	const inside = !!selection && !selection.isCollapsed && !!anchorNode && !!focusNode && el.contains(anchorNode) && el.contains(focusNode);
	const kept = inside ? { text: selection.toString(), anchor: textOffset(el, anchorNode!, anchorOffset!), focus: textOffset(el, focusNode!, focusOffset!) } : null;
	repaint();
	if (!kept || selection!.toString() === kept.text) return;
	const anchor = textPoint(el, kept.anchor, kept.anchor <= kept.focus), focus = textPoint(el, kept.focus, kept.focus < kept.anchor);
	selection!.setBaseAndExtent(anchor.node, anchor.offset, focus.node, focus.offset);
}

export const markClasses = (kind: Mark['kind']) => kind === 'pending' ? ['cm-comment-pending'] : kind === 'focused' ? ['cm-comment-anchor', 'cm-comment-focused'] : ['cm-comment-anchor'];

/**
 * Wraps the text nodes a range holds, so a mark follows the text inside formatting.
 * `interactivePending`: a chat comment queued for sending can still be edited, so its pending mark opens it like a saved one.
 */
export function wrapRange(range: Range, mark: Mark, interactivePending = false) {
	const walker = document.createTreeWalker(range.commonAncestorContainer, NodeFilter.SHOW_TEXT);
	const nodes: Text[] = [];
	for (let node = walker.nextNode(); node; node = walker.nextNode()) if (range.intersectsNode(node)) nodes.push(node as Text);
	if (range.commonAncestorContainer.nodeType === Node.TEXT_NODE) nodes.push(range.commonAncestorContainer as Text);
	const wraps: HTMLElement[] = [];
	for (const text of new Set(nodes)) {
		const part = document.createRange();
		part.selectNodeContents(text);
		if (text === range.startContainer) part.setStart(text, range.startOffset);
		if (text === range.endContainer) part.setEnd(text, range.endOffset);
		if (part.collapsed) continue;
		const wrap = document.createElement('span');
		wrap.className = ['cm-comment-wrap', ...(mark.suggestion ? ['cm-suggestion-del', ...(mark.kind === 'focused' ? ['cm-suggestion-focus'] : [])] : markClasses(mark.kind))].join(' ');
		if (mark.suggestion) { wrap.setAttribute('style', colourStyle(mark.suggestion.color)); wrap.dataset.suggestionId = mark.id; }
		addCommentId(wrap, mark);
		if (mark.unread) wrap.dataset.unread = '';
		if (interactivePending && mark.kind === 'pending') wrap.dataset.commentIds = mark.id;
		wrap.dataset.commentAria = 'true';
		wrap.setAttribute('aria-label', `Commented text: ${clean(part.toString())}`);
		part.surroundContents(wrap);
		wraps.push(wrap);
	}
	const last = wraps[wraps.length - 1];
	if (mark.suggestion && last) {
		const insert = suggestionInsert(mark, mark.suggestion);
		last.after(insert);
		// Struck text with nothing after it in its cell: the replacement goes under it, so the cell is as wide as the wider of the two, not both side by side, and the columns beside it keep their share of the table.
		if (!insert.nextSibling?.textContent?.trim()) insert.classList.add('cm-suggestion-insert-below');
	}
}

/** The inserted text of a suggestion in a cell: drawn by CSS from an attribute, so it is neither selectable nor part of the cell's text. */
export function suggestionInsert(mark: Mark, suggestion: CellSuggestion): HTMLElement {
	const insert = document.createElement('span');
	insert.className = ['cm-suggestion-insert', 'cm-suggestion-insert-after', ...(mark.kind === 'focused' ? ['cm-suggestion-focus'] : [])].join(' ');
	insert.setAttribute('style', colourStyle(suggestion.color));
	insert.dataset.suggestionId = mark.id;
	insert.dataset.insert = suggestion.insert;
	insert.contentEditable = 'false';
	insert.setAttribute('aria-hidden', 'true');
	addCommentId(insert, mark);
	return insert;
}

/** Whether text sits in a diagram or a non-editable part drawn inside the cell. The whole table widget is non-editable, so the check stops at the cell. */
function inDrawnPart(node: Node, cell: HTMLElement): boolean {
	for (let el = node.parentElement; el && el !== cell; el = el.parentElement) {
		if (el instanceof SVGElement || el.getAttribute('contenteditable') === 'false') return true;
	}
	return false;
}

/** A cell's visible text nodes, leaving out a diagram's or image's own text and the blank nodes between elements. */
function cellTextNodes(cell: HTMLElement): Text[] {
	const walker = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT, {
		acceptNode: (node) => inDrawnPart(node, cell) || !(node as Text).data.trim() ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT,
	});
	const nodes: Text[] = [];
	for (let node = walker.nextNode(); node; node = walker.nextNode()) nodes.push(node as Text);
	return nodes;
}

/**
 * The drawn text of `from`..`to` (offsets into the table's `src`) inside `span`'s drawn `cell`, or null when the drawn text
 * does not show that part where the source has it (formatting, or the same words drawn more or less often than written).
 */
export function cellTextRange(cell: HTMLElement, src: string, span: CellSpan, from: number, to: number): Range | null {
	const text = src.slice(span.from, span.to), part = src.slice(Math.max(from, span.from), Math.min(to, span.to));
	const inSource = occurrences(text, part);
	const index = inSource.indexOf(Math.max(from, span.from) - span.from);
	const found = occurrences(cell.textContent ?? '', part);
	if (index < 0 || found.length !== inSource.length || found[index] === undefined) return null;
	const range = document.createRange();
	const walker = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
	let seen = 0, startSet = false;
	for (let node = walker.nextNode() as Text | null; node; node = walker.nextNode() as Text | null) {
		const length = node.data.length;
		if (!startSet && found[index] < seen + length) { range.setStart(node, found[index] - seen); startSet = true; }
		if (startSet && found[index] + part.length <= seen + length) { range.setEnd(node, found[index] + part.length - seen); return range; }
		seen += length;
	}
	return null;
}

/** Draws text a suggestion adds at `at`, with nothing struck: whole lines after a row as rows, and words inside a cell after the words they follow. */
function paintInsertion(el: HTMLElement, src: string, cells: CellSpan[], cellAt: ReturnType<typeof cellLookup>, mark: Mark, suggestion: CellSuggestion, at: number) {
	const drawn = (insert: string) => suggestionInsert(mark, { ...suggestion, insert });
	const lines = addedLines(src, at, suggestion.insert);
	if (lines) {
		drawAddedLines(el, lines, (text) => {
			const insert = drawn(text);
			insert.classList.remove('cm-suggestion-insert-after');
			return insert;
		}, (added) => addCommentId(added, mark));
		return;
	}
	const span = cells.find((cell) => cell.from < at && at <= cell.to), cell = span && cellAt(span);
	// The open cell's text is its editor's, which draws this itself (`paintOpenCell`).
	if (!span || !cell || cell.querySelector(CELL_EDITOR)) return;
	const before = cellTextRange(cell, src, span, span.from, at);
	if (!before) { cell.append(drawn(suggestion.insert)); return; }
	before.collapse(false);
	before.insertNode(drawn(suggestion.insert));
}

export function paintTable(el: HTMLElement, base: number, src: string, marks: Mark[]) {
	const cells = tableCells(src), cellAt = cellLookup(el);
	for (const mark of marks) {
		const from = mark.from - base, to = mark.to - base;
		if (mark.suggestion && from === to) { paintInsertion(el, src, cells, cellAt, mark, mark.suggestion, from); continue; }
		if (from <= 0 && to >= src.length) {
			el.classList.add(mark.kind === 'pending' ? 'cm-comment-block-pending' : 'cm-comment-block', ...(mark.kind === 'focused' ? ['cm-comment-block-focused'] : []));
			addCommentId(el, mark);
			continue;
		}
		const hit = cells.filter((span) => intersectsCell(span, from, to));
		for (const span of hit) {
			const cell = cellAt(span);
			if (!cell) continue;
			// A mark inside one cell wraps the characters it covers; a mark across cells, or covering a whole cell, marks each cell's text.
			const inside = hit.length === 1 && (from > span.from || to < span.to || !!mark.suggestion);
			// The open cell's text is its editor's, which draws such a mark itself: `paintOpenCell` writes it into `cellMarksField`
			// (`widget-cell-comment.ts`).
			const open = !!cell.querySelector(CELL_EDITOR);
			if (inside && open) continue;
			const range = inside ? cellTextRange(cell, src, span, from, to) : null;
			if (range) { wrapRange(range, mark); continue; }
			// A whole cell is marked on its text, as a text comment is; only a cell with no text, or an open cell (whose text is its
			// editor's), is marked as a cell.
			const texts = mark.suggestion || open ? [] : cellTextNodes(cell);
			if (texts.length) {
				for (const text of texts) {
					// Another whole-cell comment already drew this text: it joins that mark, in paint order, as it did on the cell.
					const drawn = text.parentElement;
					if (drawn?.classList.contains('cm-comment-wrap') && drawn.childNodes.length === 1 && !drawn.dataset.suggestionId) { drawn.classList.add(...markClasses(mark.kind)); addCommentId(drawn, mark); if (mark.unread) drawn.dataset.unread = ''; continue; }
					const range = document.createRange();
					range.selectNodeContents(text);
					wrapRange(range, mark);
				}
				continue;
			}
			cell.classList.add(...markClasses(mark.kind));
			addCommentId(cell, mark);
			if (mark.unread) cell.dataset.unread = '';
			cell.dataset.commentAria = 'true';
			// The label replaces the name the cell's content would give it, so a cell with no text is named by its images' alt text.
			const name = clean(cell.textContent ?? '') || clean([...cell.querySelectorAll('img')].map((img) => img.alt).join(' '));
			cell.setAttribute('aria-label', `Commented cell: ${name}`);
		}
	}
}
