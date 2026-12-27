import { Transaction, type StateEffectType } from '@codemirror/state';
import { EditorView } from '@codemirror/view';
import { NEAR_BOTTOM_PX } from '$lib/nearBottom';
import { drawnTableAt, tableRowAt, tableRowAtHeight } from '$lib/cm/widget-blocks';
import { frameLayoutTop, frameTop } from '$lib/documentPlaceFrame';

/**
 * The reader's place: the line at the top of the editor's view and how far below the document pane's top edge that line
 * starts. The pane holds the header row and the editor, so a notice or the review bar growing in the header moves the
 * editor and its text but not this edge, and the place still says where the reader had the line on screen. Something
 * laid out above the pane (a status banner) moves the edge itself; the keeper moves its place the other way by as much,
 * so the line stays where the reader had it. The line is
 * found and laid through CodeMirror's height map, so it is known for text the editor has not drawn yet. A table is one
 * block to the editor, so inside a drawn table the place is the row at the edge, found and laid from the drawn rows: a
 * row above it growing, shrinking or inserted in the same table then moves the place with the text.
 *
 * `scrollTop` is the offset it was read at; at 0 or less the reader is at the very start, and the place is the start
 * itself, whatever the header does. Only a notice above the pane, arriving while the person is in the text, turns the
 * start into a line to hold (`startHold`). `end` marks a reader following text appended to the end; the place is the end.
 */
export interface TextDocumentPlace {
	from: number;
	top: number;
	scrollTop: number;
	end?: boolean;
}

/** How far below the frame edge the line block holding `from` starts, or inside a drawn table the row holding it. */
export function placeTop(view: EditorView, from: number): number {
	const pos = Math.min(from, view.state.doc.length), block = view.lineBlockAt(pos), table = drawnTableAt(view, pos);
	const row = table && tableRowAt(view, table, pos);
	return (row ? row.rect.top : view.documentTop + block.top) - frameTop(view);
}

/** Runs CodeMirror's pending measure now, so its heights are the layout's (its own resize handling waits 50 ms). */
function measureNow(view: EditorView): void {
	view.requestMeasure();
	view.lineBlockAtHeight(0);
}

/**
 * What the reader's place anchors on at a scroller edge (`edge` and `bottom` are the scroller's top and bottom on screen):
 * the line block there, or inside a drawn table the row there. Every holder of the reader's place uses this one rule.
 */
export function placeAnchorAt(view: EditorView, edge: number, bottom: number): { from: number; row: { pos: number; rect: DOMRect } | null } {
	const block = view.lineBlockAtHeight(edge - view.documentTop), table = drawnTableAt(view, block.from);
	let row = table && tableRowAtHeight(view, table, edge);
	// A row cut off at the edge is context above the reader; the place is the next row, the first one wholly started in view,
	// or the line after the table when the cut-off row is its last, so that the cut-off row growing or shrinking moves only itself.
	let from = block.from;
	if (row && row.rect.top < edge - 0.5 && row.rect.bottom < bottom) {
		const next = tableRowAtHeight(view, table!, row.rect.bottom);
		if (next && next.pos !== row.pos) row = next;
		else if (block.to < view.state.doc.length) [row, from] = [null, view.lineBlockAt(block.to + 1).from];
	} else if (!row && view.documentTop + block.top < edge - 0.5 && view.documentTop + block.bottom < bottom && block.to < view.state.doc.length) {
		// A partially visible paragraph may rewrap; hold the first whole line after it instead.
		from = view.lineBlockAt(block.to + 1).from;
	}
	return { from: row ? row.pos : from, row: row || null };
}

/** Reads the reader's place: the line at the scroller's top edge, at the current offset or at `scrollTop`. */
export function captureDocumentPlace(view: EditorView, scrollTop?: number): TextDocumentPlace {
	measureNow(view);
	const scroller = view.scrollDOM;
	const at = scrollTop ?? scroller.scrollTop;
	// At another offset the text sits lower by the difference.
	const shift = scroller.scrollTop - at;
	const box = scroller.getBoundingClientRect();
	const { from, row } = placeAnchorAt(view, box.top - shift, box.bottom - shift);
	if (row) return { from, top: row.rect.top + shift - frameTop(view), scrollTop: at };
	return { from, top: view.documentTop + shift + view.lineBlockAt(from).top - frameTop(view), scrollTop: at };
}

/**
 * Each editor's place to hold, the offset last left by `applyPlace` or by the reader (so its own scroll is not taken for
 * the reader's, and a cut to the end of the range is known for the browser's), and whether a frame is already asked to
 * lay the place. The place is the keeper's own copy: a change moves its line in place,
 * and it stays the same place until something sets another.
 */
interface Keeper {
	target: TextDocumentPlace | null;
	applied: number;
	frame: boolean;
	/** The scroller width the place was taken or set at; null before the first. */
	width: number | null;
	contentWidth: number | null;
	hand: boolean;
	/** Where the pane was laid out on the page when the place was last taken, set or laid. */
	edge: number;
	/** How far a text that fits its pane can scroll, so it stays still while the pane is lower; 0 when nothing is held so. */
	room: number;
}

const keepers = new WeakMap<EditorView, Keeper>();

function keeperOf(view: EditorView): Keeper {
	let keeper = keepers.get(view);
	if (!keeper) keepers.set(view, keeper = { target: null, applied: Number.NaN, frame: false, width: null, contentWidth: null, hand: false, edge: 0, room: 0 });
	return keeper;
}

/** The place the editor holds now; null while CodeMirror scrolls somewhere on its own. */
export function heldPlace(view: EditorView): TextDocumentPlace | null {
	return keepers.get(view)?.target ?? null;
}

/** Makes `place` the one the editor holds (a tab return, an image Back) and lays it; returns the place held. */
export function holdPlace(view: EditorView, place: TextDocumentPlace, selectedSubject = false): TextDocumentPlace {
	const keeper = keeperOf(view);
	if (selectedSubject) keeper.hand = false;
	const held = take(view, keeper, { ...place });
	applyPlace(view);
	return held;
}

/** Makes `place` the keeper's, as it stands in the pane and the scroller now. */
function take(view: EditorView, keeper: Keeper, place: TextDocumentPlace): TextDocumentPlace {
	[keeper.target, keeper.width, keeper.contentWidth, keeper.edge] = [place, view.scrollDOM.clientWidth, view.contentDOM.clientWidth, frameLayoutTop(view)];
	return place;
}

/**
 * Lets CodeMirror scroll on its own (to the caret, or to a comment's text) and takes the reader's place again from where
 * it leaves them, in a frame registered after its measure. Until then nothing is held, so nothing scrolls back.
 */
export function releasePlace(view: EditorView): void {
	const keeper = keeperOf(view);
	keeper.target = null;
	requestAnimationFrame(() => {
		if (keeper.target === null && view.dom.isConnected) take(view, keeper, captureDocumentPlace(view));
	});
}

/** Where the cursor, or the moving end of a selection, is on screen; null while the person is not in the text. */
function inTextTop(view: EditorView): number | null {
	const selection = document.getSelection(), node = selection?.focusNode, content = view.contentDOM;
	if (!selection || !node || !content.contains(node)) return null;
	if (selection.isCollapsed && !content.contains(document.activeElement)) return null;
	const range = document.createRange();
	range.setStart(node, selection.focusOffset);
	const rect = range.getClientRects()[0];
	if (rect) return rect.top;
	// An empty line has no text to measure.
	const at = node.childNodes[selection.focusOffset] ?? node;
	return (at instanceof Element ? at : at.parentElement!).getBoundingClientRect().top;
}

/**
 * How far the text at the very start scrolls when the pane is laid `lower` px down. Someone only looking at the start keeps
 * its title in view, and the text moves with the pane. Someone typing or selecting keeps the text still and the title goes
 * under the edge, but never so far that the line they are in goes with it.
 */
function startHold(view: EditorView, lower: number): number {
	const at = inTextTop(view);
	if (at === null) return 0;
	return Math.max(0, Math.min(lower, Math.floor(at - view.scrollDOM.getBoundingClientRect().top)));
}

/** Lets a text that fits its pane scroll by `room` px (the theme's `--reading-room`); a longer one has its own range. */
function makeRoom(view: EditorView, keeper: Keeper, room: number): void {
	keeper.room = Math.max(0, room);
	view.scrollDOM.style.setProperty('--reading-room', `${keeper.room}px`);
}

/** Passes over a layout the editor is still measuring: each correction of its estimated heights moves the line. */
const MAX_PASSES = 4;

/**
 * The one writer of a document's scroll offset. Lays the held place where it belongs: the start at 0, the end at the
 * end, a line where the height map puts it less its distance from the frame edge. The offset is worked out whole each
 * time, never added to the one before, so the pixel the browser rounds off one write is not carried into the next.
 * It is clamped to the scroll range and written only when it is half a pixel or more off. When the pane is laid out lower or
 * higher (a status banner above it), the place first moves the other way by as much, or at the start by `startHold`; a page
 * scroll is left alone, since it moves the pane and its text together. A pane that goes back up and leaves the text at
 * offset 0 leaves the reader at the start again. Returns whether it moved.
 */
export function applyPlace(view: EditorView): boolean {
	const keeper = keepers.get(view);
	const target = keeper?.target;
	if (!keeper || !target || !view.dom.isConnected) return false;
	const scroller = view.scrollDOM;
	const edge = frameLayoutTop(view);
	// A pane laid out at no height (hidden) has no place on the page to hold the line against.
	const lower = scroller.clientHeight > 0 ? edge - keeper.edge : 0;
	if (lower) {
		keeper.edge = edge;
		const atStart = !target.end && target.scrollTop <= 0;
		if (atStart) measureNow(view);
		else target.top -= lower;
		const hold = atStart && lower > 0 ? startHold(view, lower) : lower;
		if (atStart && hold > 0) Object.assign(target, { scrollTop: hold, top: placeTop(view, target.from) + scroller.scrollTop - hold });
		if (keeper.room || (atStart && hold > 0)) makeRoom(view, keeper, keeper.room + hold);
	}
	let moved = false;
	for (let pass = 0; pass < MAX_PASSES; pass++) {
		measureNow(view);
		const max = scroller.scrollHeight - scroller.clientHeight;
		const wanted = target.end ? max : target.scrollTop <= 0 ? 0 : scroller.scrollTop + placeTop(view, target.from) - target.top;
		const next = Math.max(0, Math.min(max, wanted));
		if (Math.abs(next - scroller.scrollTop) < 0.5) break;
		scroller.scrollTop = next;
		moved = true;
	}
	keeper.applied = scroller.scrollTop;
	if (lower < 0 && !target.end && keeper.applied <= 0) Object.assign(target, { scrollTop: 0 });
	return moved;
}

/**
 * Lays the place in the next frame, before it paints. A layout read inside the dispatching task can include a notice the
 * same task takes away again, which no frame paints and no resize observation reports.
 */
function applyBeforePaint(view: EditorView): void {
	const keeper = keeperOf(view);
	if (keeper.frame) return;
	keeper.frame = true;
	requestAnimationFrame(() => {
		keeper.frame = false;
		applyPlace(view);
	});
}

/** True when a non-user transaction only inserts text at the end of the document, judged by where it changes it. */
function isRemoteAppend(transaction: Transaction): boolean {
	if (!transaction.docChanged || transaction.annotation(Transaction.userEvent) !== undefined) return false;
	const end = transaction.startState.doc.length;
	let append = true;
	transaction.changes.iterChanges((fromA, toA, _fromB, _toB, inserted) => {
		if (fromA !== end || toA !== end || inserted.length === 0) append = false;
	});
	return append;
}

/** The effect type behind `EditorView.scrollIntoView`; CodeMirror exports the constructor but not the type it tests with. */
const SCROLL_INTO_VIEW = (EditorView.scrollIntoView(0) as unknown as { type: StateEffectType<unknown> }).type;

/**
 * Applies the editor's transactions and keeps the reader's place across them. The held line moves with the text the
 * change moves; a change the reader did not make is laid out and the place laid at once, so the scroll CodeMirror makes
 * to keep its own anchor is not taken for the reader's, and laid again before the next paint, so the text in view stays
 * where it is while others edit the document. A remote append follows the live edge when the reader is already as
 * near it as chat considers near. A transaction that scrolls (the reader's typing, a jump to a comment) lets CodeMirror
 * scroll, and the place is taken again from where it lands.
 */
export function dispatchKeepingPlace(transactions: readonly Transaction[], view: EditorView): void {
	const scroller = view.scrollDOM;
	const followAppend = transactions.some(isRemoteAppend)
		&& scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < NEAR_BOTTOM_PX;
	const remoteChange = transactions.some((tr) => tr.docChanged && tr.annotation(Transaction.userEvent) === undefined);
	const scrolls = transactions.some((tr) => tr.scrollIntoView || tr.effects.some((effect) => effect.is(SCROLL_INTO_VIEW)));
	view.update(transactions);
	const keeper = keeperOf(view);
	if (keeper.target && transactions.some((tr) => tr.docChanged)) {
		const from = transactions.reduce((pos, tr) => tr.changes.mapPos(pos, 1), keeper.target.from);
		keeper.target.from = view.state.doc.lineAt(from).from;
	}
	if (scrolls) releasePlace(view);
	else if (followAppend) holdPlace(view, { ...captureDocumentPlace(view), end: true });
	else if (remoteChange) {
		measureNow(view);
		applyPlace(view);
		applyBeforePaint(view);
	}
}

/**
 * The reader's own input on the scroller. Keys count too: with focus on a margin card or field drawn inside the scroller,
 * Space, Page Down and the arrows scroll it natively, not through the editor's transactions. A key that moves the layout
 * (a panel shortcut) comes before the width it changes, and that change clears the mark.
 */
const BY_HAND = ['wheel', 'touchstart', 'pointerdown', 'keydown'] as const;

/**
 * Holds the reader's place in this editor until the returned stop is called: takes it at first open and from every
 * scroll of the reader's, and lays it again from the editor's one resize observation, which sees the editor's box move
 * or grow (a notice or the review bar in the header above it) and its text rewrap, after layout and before paint.
 *
 * While the text rewraps at another width, CodeMirror scrolls to keep its own anchor, the top of the line block at the
 * edge, from inside its measure and its scroll handler. That block is the paragraph the place skips when it is cut off,
 * so its scroll is not the reader's: at a width other than the one the place was taken at, a scroll lays the place again
 * instead of taking it, unless the reader has scrolled by hand (wheel, touch, a press or a key on the scroller) since the
 * width last changed. The resize observation that sees the new width lays the rewrap itself (`applyPlace` has CodeMirror
 * measure first, so its anchor scroll for the rewrap comes inside that call), and the place is then held at that width:
 * a later scroll with no input on the page (the browser's find bar, a screen reader's cursor) is the reader's again.
 */
export function keepPlaceWhenEditorMoves(view: EditorView): () => void {
	const scroller = view.scrollDOM;
	const keeper = keeperOf(view);
	take(view, keeper, captureDocumentPlace(view));
	keeper.applied = scroller.scrollTop;
	const byHand = () => { keeper.hand = true; };
	const widthChanged = () => scroller.clientWidth !== keeper.width || view.contentDOM.clientWidth !== keeper.contentWidth;
	const onScroll = () => {
		// The editor grew back past the text below the view and the browser cut the offset to the new end: that scroll is
		// the browser's, and the resize observation that follows lays the place again.
		const max = scroller.scrollHeight - scroller.clientHeight;
		if (keeper.applied > max && scroller.scrollTop >= max - 1) return;
		if (Math.abs(scroller.scrollTop - keeper.applied) < 1) return;
		if (keeper.target && !keeper.hand && widthChanged()) {
			applyPlace(view);
			return;
		}
		take(view, keeper, captureDocumentPlace(view));
		keeper.applied = scroller.scrollTop;
	};
	const observer = typeof ResizeObserver === 'function' ? new ResizeObserver(() => {
		const changed = widthChanged();
		// The text rewrapping under an earlier press is the layout's move, not the reader's.
		if (changed) keeper.hand = false;
		applyPlace(view);
		if (changed) [keeper.width, keeper.contentWidth] = [scroller.clientWidth, view.contentDOM.clientWidth];
	}) : null;
	observer?.observe(scroller);
	observer?.observe(view.contentDOM);
	scroller.addEventListener('scroll', onScroll, { passive: true });
	for (const kind of BY_HAND) scroller.addEventListener(kind, byHand, { capture: true, passive: true });
	return () => {
		observer?.disconnect();
		scroller.removeEventListener('scroll', onScroll);
		for (const kind of BY_HAND) scroller.removeEventListener(kind, byHand, { capture: true });
		keepers.delete(view);
	};
}

/** Reports the place the editor holds at most once a frame while it scrolls, until the returned stop is called. */
export function reportDocumentPlaceOnScroll(view: EditorView, report: (place: TextDocumentPlace) => void): () => void {
	let frame = 0;
	const send = () => {
		frame = 0;
		const held = heldPlace(view);
		report(held ? { ...held } : captureDocumentPlace(view));
	};
	const onScroll = () => { if (!frame) frame = requestAnimationFrame(send); };
	view.scrollDOM.addEventListener('scroll', onScroll, { passive: true });
	return () => {
		view.scrollDOM.removeEventListener('scroll', onScroll);
		if (frame) cancelAnimationFrame(frame);
	};
}
