import { StateField, StateEffect, type EditorState } from '@codemirror/state';
import { Decoration, type DecorationSet, EditorView } from '@codemirror/view';
import { hiddenBySheet, overlaySheet, sheetOverlays, visibleRegion, type Box } from './visible-region';
import { widgetTarget } from './widget-scroll';
import { releasePlace } from '$lib/documentReadingPlace';
import type { ImageRegion } from '$lib/api/docs';
import { mapCommentRange } from './comment-range';
import { keptWhole, sheetRaised } from '$lib/sheetClearance';

/** An open suggestion on a comment range (`suggestion-marks.ts` draws it in place of the anchor highlight). */
export interface InlineSuggestion {
	/** The text the range must still hold: a local edit that changes it ends the suggestion at once. */
	quote: string;
	insert: string;
	/** The suggesting agent's presence colour. */
	color: string;
	/** False for a suggestion overlapped by an earlier open one: card only, tinted only while focused. */
	inline: boolean;
	/** Its Accept is in flight. */
	busy?: boolean;
}

export interface CommentRange {
	from: number;
	to: number;
	id: string;
	focused?: boolean;
	onMarkerFocus?: (ids: string[], opener: HTMLElement, anchor?: () => DOMRect | null, click?: MouseEvent, fromText?: boolean) => void;
	suggestion?: InlineSuggestion;
	/** A point, not a passage: drawn as a margin marker only, with no highlight (its text was deleted, or an accepted suggestion deleted it). */
	point?: boolean;
	/** A pin on an image or diagram region: drawn by its pin, never as a highlight on the whole block. */
	region?: boolean;
	/** What that pin draws (`image-pins.ts`): its box or point on the image, its number and its author's colour. */
	pin?: { region: ImageRegion; number: number; color: string };
	/** The thread has something the reader has not opened, the comment itself or a reply: its highlight carries the new sign, named for it (`comment-new-signs.ts`). */
	unread?: 'comment' | 'reply';
	/** Its text was just typed over: the rest of the word typed at its end joins it (`mapCommentRange`). */
	open?: boolean;
}

export const setCommentRanges = StateEffect.define<CommentRange[]>();

/**
 * What the editor repaints on: the ranges are sent to it again only when this changes. It is the ranges' own data, every field of
 * each, so a field added to `CommentRange` is in it without being listed here. Only the callbacks are left out (JSON has no
 * functions): they are new closures on every build and draw nothing.
 */
export const paintSignature = (ranges: CommentRange[]): string => JSON.stringify(ranges);

export { caretAtPress, highlightAtPress, highlightsAtPress, pickHighlight } from './comment-press';

const anchor = Decoration.mark({ class: 'cm-comment-anchor' });
const anchorFocused = Decoration.mark({ class: 'cm-comment-anchor cm-comment-focused' });
/** An unread thread's highlight names its thread, so its sign can find where the highlight ends. */
const markOf = (range: CommentRange) => !range.unread ? (range.focused ? anchorFocused : anchor)
	: Decoration.mark({ class: range.focused ? 'cm-comment-anchor cm-comment-focused' : 'cm-comment-anchor', attributes: { 'data-comment-new': range.id, 'data-unread': '' } });

// A suggestion with an empty quote is a pure insertion: its range is a point.
const located = (range: CommentRange) => range.from < range.to || (range.suggestion !== undefined && range.from === range.to) || (!!range.point && range.from === range.to);
const holdsQuote = (range: CommentRange, text: { sliceString(from: number, to: number): string }) =>
	!range.suggestion || text.sliceString(range.from, range.to) === range.suggestion.quote;

/**
 * The located threads, in the order the document gives them: the one owner of comment ranges. The highlights
 * and the margin rail both read it, so an edit that collapses an anchor removes its highlight and its marker
 * together.
 */
export const commentRanges = StateField.define<CommentRange[]>({
	create() { return []; },
	update(ranges, tr) {
		for (const effect of tr.effects) {
			// The comments' own positions arrive without the open end the typing here gave a range: it stays while they agree.
			if (effect.is(setCommentRanges)) ranges = effect.value.filter(located).map((range) =>
				ranges.some((was) => was.open && was.id === range.id && was.from === range.from && was.to === range.to) ? { ...range, open: true } : range);
		}
		if (!tr.docChanged) return ranges;
		return ranges
			// A pure insertion's empty range is neither text nor a point: text typed at it ends it, as before.
			.map((range) => range.point || range.from < range.to
				? { ...range, ...mapCommentRange(range.point ? { from: range.from, to: range.from } : range, tr.changes) }
				: { ...range, from: tr.changes.mapPos(range.from, 1), to: tr.changes.mapPos(range.to, -1) })
			.filter((range) => located(range) && holdsQuote(range, tr.newDoc));
	}
});

/** The comments whose text was just typed over in `state`: the one owner of an editor's open ends, which the cards follow. */
export const openCommentIds = (state: EditorState): ReadonlySet<string> =>
	new Set(state.field(commentRanges, false)?.filter((range) => range.open).map((range) => range.id));

/** The anchor highlights, derived from `commentRanges`. A suggestion's range has none: its own marks replace it. */
export const commentMarks = [
	commentRanges,
	EditorView.decorations.compute([commentRanges], (state): DecorationSet =>
		Decoration.set(state.field(commentRanges).filter((range) => !range.suggestion && !range.point)
			.map((range) => markOf(range).range(range.from, range.to)), true)),
];

// A far jump lands on estimated line heights. The lines it reveals are measured
// afterwards, taller, and CodeMirror's scroll anchoring keeps the top line
// still, so the target drifts down (about 1,200px on a 70-paragraph document).
// Check in a later frame, once the scroll is applied and the revealed lines are
// measured, and jump again until the target stays on screen.
export const MAX_SCROLL_PASSES = 8;
const centreKey = {};
const STEADY_CHECKS = 2;

/**
 * `quote-tap` leaves a quoted passage at the top of the canvas for the half-height comment sheet. `draft` never scrolls a target
 * already placed in view. `comment-save` leaves the page where the reader has it, unless the phone sheet hides the comment's text.
 */
export type ScrollOrigin = 'navigation' | 'draft' | 'comment-save' | 'quote-tap';

const QUOTE_MARGIN = 8;
const READER_INPUTS = ['wheel', 'touchstart', 'keydown'] as const;
const within = (box: Box | null, band: Box) => !!box && box.top >= band.top && box.bottom <= band.bottom;
// scrollTop rounds to a device pixel, so a tall target lands within half of one of its place. Measured on tall table rows at 320, 393
// and 1440 wide, device pixel ratio 1: at most 0.47 px (0.19, 0.47, 0.36). 1 px covers that at every ratio.
const TALL_SLACK = 1;
// A target taller than the band can never be inside it, so it is placed once its top sits at the band's top (under the quote margin
// when it is placed with one). Asking more of it would send every check after a jump that lands it no nearer.
const placed = (box: Box | null, band: Box, margin: number) => !!box && (box.bottom - box.top > band.bottom - band.top
	? box.top >= band.top - TALL_SLACK && box.top <= band.top + margin + TALL_SLACK
	: within(box, band));

// Where a target is drawn now: a text position, or its row in a table (a diagram, whole). Null while it is not drawn.
const boxAt = (current: EditorView, target: number, widget: ReturnType<typeof widgetTarget>): Box | null => widget ? widget.box(current) : current.coordsAtPos(Math.min(target, current.state.doc.length));

/** A pressed highlight's text, from its first line to its last. A widget (a table cell, a diagram) or a point is its one box. */
function spanBoxAt(current: EditorView, from: number, to: number, widget: ReturnType<typeof widgetTarget>): Box | null {
	const first = boxAt(current, from, widget);
	if (!first || widget || to <= from) return first;
	const end = current.coordsAtPos(Math.min(to, current.state.doc.length), -1);
	return end ? { top: first.top, bottom: Math.max(first.bottom, end.bottom) } : first;
}

/**
 * What a sheet opened from a pressed highlight keeps visible above itself: the whole highlight when `keptWhole` says so (at most three lines),
 * else the line that was pressed (`at`): its box in the viewport, with `regionTop` where the visible document starts, which together
 * tell the sheet how far up it may rise and where the text has to be put.
 */
export function pressSpan(view: EditorView, range: { from: number; to: number }, at: number): { top: number; bottom: number; height: number; regionTop: number } | null {
	const length = view.state.doc.length;
	const whole = spanBoxAt(view, Math.min(range.from, length), Math.min(range.to, length), widgetTarget(view, Math.min(range.from, length)));
	const widget = widgetTarget(view, Math.min(at, length)), drawn = boxAt(view, Math.min(at, length), widget);
	// A table row or a diagram is one box with no lines of its own: it is measured in the document's lines, and past three of them only its top line is kept.
	const line = widget && drawn ? { top: drawn.top, bottom: drawn.top + view.defaultLineHeight } : drawn;
	if (!whole || !line) return null;
	const lineHeight = line.bottom - line.top, regionTop = visibleRegion(view).band.top;
	const box = keptWhole(whole.bottom - whole.top, lineHeight) ? whole : line;
	return { top: box.top, bottom: box.bottom, height: box.bottom - box.top, regionTop };
}

/**
 * Whether a sheet or keyboard movement has just covered the text at `from`: the reader had it in view before, inside `before` (the
 * band as of the last movement), and the band now leaves it out. Text the reader had scrolled out of view is not covered by a movement.
 * Returns the band now, which is the next movement's `before`.
 */
export function coveredByMove(view: EditorView, from: number, before: Box | null): { band: Box; covered: boolean } {
	const { band } = visibleRegion(view);
	const target = Math.min(from, view.state.doc.length), box = boxAt(view, target, widgetTarget(view, target));
	return { band, covered: !!before && within(box, before) && !within(box, band) };
}

/** Track the previous visible band while a sheet opens or moves. */
export function createSheetCoverage() {
	let before: Box | null = null;
	return (view: EditorView | undefined, from: number, opening: boolean): boolean => {
		if (!view) return opening;
		const { band, covered } = coveredByMove(view, from, opening ? null : before);
		before = band;
		return opening || covered;
	};
}

/** The frame watch of the jump that last moved the reader: one at a time, so a new jump retires the previous one. */
const placedIn = new WeakMap<EditorView, () => void>();

export function scrollToRange(view: EditorView, from: number, _to: number, origin: ScrollOrigin = 'navigation') {
	const target = Math.min(from, view.state.doc.length);
	const widget = widgetTarget(view, target);
	const quote = origin === 'quote-tap';
	// A host can reserve more breathing room beneath its own controls without changing other document surfaces.
	const requestedMargin = Number.parseFloat(getComputedStyle(view.dom).getPropertyValue('--comment-jump-margin'));
	const quoteMargin = Number.isFinite(requestedMargin) && requestedMargin >= 0 ? requestedMargin : QUOTE_MARGIN;
	const boxOf = (current: EditorView) => boxAt(current, target, widget);
	if (origin === 'comment-save' && !hiddenBySheet(view, boxOf(view))) return;
	if (origin === 'draft' && placed(boxOf(view), visibleRegion(view).band, quoteMargin)) return;
	// With comments in the margin the cards move to the line, so a visible line never makes the document scroll.
	if (view.dom.closest('.doc')?.querySelector('.canvas-comment-drawer.margin') && placed(boxOf(view), visibleRegion(view).band, quoteMargin)) return;
	// A drawn widget row is placed with the scroller inside CodeMirror's measure cycle: CodeMirror's own scroll target is the
	// whole replaced block, which centres on the block's middle. Anything else, and a widget not drawn yet, goes to CodeMirror.
	const jump = () => {
		if (widget?.box(view)) {
			view.requestMeasure({
				key: widget,
				read: (current) => ({ box: widget.box(current), ...visibleRegion(current) }),
				write: ({ box, band, scroller }, current) => {
					if (done) return;
					widget.reveal(current);
					// Centred in the band, but never above its top: a row taller than the band starts at the top and runs on below.
					if (box) scroller.scrollTop += box.top - (quote ? band.top + quoteMargin : Math.max(band.top, (band.top + band.bottom - (box.bottom - box.top)) / 2));
				},
			});
			// The reader's place is taken again from where this lands.
			releasePlace(view);
			return;
		}
		// With a sheet over the pane CodeMirror's own centre is the pane's, which a short band (a phone held sideways) leaves under the sheet: centre in the band instead.
		if (!widget && !quote && sheetOverlays(view) && boxOf(view)) {
			view.requestMeasure({
				key: centreKey,
				read: (current) => ({ box: boxAt(current, target, null), ...visibleRegion(current) }),
				write: ({ box, band, scroller }) => { if (!done && box) scroller.scrollTop += (box.top + box.bottom) / 2 - (band.top + band.bottom) / 2; },
			});
			releasePlace(view);
			return;
		}
		view.dispatch({ effects: EditorView.scrollIntoView(widget?.start ?? target, quote || widget ? { y: 'start', yMargin: quoteMargin } : { y: 'center' }) });
	};
	const nextFrame = (run: () => void) => view.dom.ownerDocument.defaultView?.requestAnimationFrame(() => {
		if (view.dom.isConnected) run();
	});
	let steady = 0;
	let settledPass = 0;
	let done = false;
	// The frame the reader is being placed in moves under a jump: opening the comments drawer takes width from the pane at
	// 1440, every line above the landing rewraps, and the landing shifts after the frame checks have stopped. Watch the
	// scroller's own box for as long as this jump holds the reader's place, and take the place again when that box moves;
	// a reader scroll ends the watch, so nothing here pulls the reader back. Its first callback only reports the size the
	// box already has, which is not a move.
	let seenSize = false;
	// A late image can change which element is the scroller, so each listener comes off the element it went on.
	const listening: Array<[HTMLElement, string]> = [];
	const listen = (type: string) => {
		const scroller = visibleRegion(view).scroller;
		scroller.addEventListener(type, onMove, { passive: true });
		listening.push([scroller, type]);
	};
	const stop = () => {
		done = true;
		watch?.disconnect();
		for (const [scroller, type] of listening.splice(0)) scroller.removeEventListener(type, onMove);
		if (placedIn.get(view) === stop) placedIn.delete(view);
	};
	const onMove = () => stop();
	let seenWidth = visibleRegion(view).scroller.getBoundingClientRect().width;
	const watch = typeof ResizeObserver === 'function' ? new ResizeObserver(() => {
		if (!seenSize) { seenSize = true; return; }
		if (done) return;
		// A sheet the reader pulled up is their own move, as a scroll is: the keyboard that follows it moves nothing.
		if (sheetRaised(overlaySheet(view))) { stop(); return; }
		// Only a change of width rewraps the lines above the landing and moves it. A pane that only grows or shrinks in height (the
		// keyboard, a composer growing, a sheet resizing) leaves the landing where it is, and placing it again is a move the reader
		// did not ask for.
		const width = visibleRegion(view).scroller.getBoundingClientRect().width;
		if (width === seenWidth) return;
		seenWidth = width;
		steady = 0;
		check(settledPass);
	}) : null;
	placedIn.get(view)?.();
	placedIn.set(view, stop);
	// The reader's own wheel, touch or key ends the placement at once, not only after it has settled.
	for (const input of READER_INPUTS) listen(input);
	// CodeMirror refuses a dispatch during its measure cycle, so a repeat jump
	// waits for the next frame.
	// A retired jump may still have a frame or a measure queued: each one checks `done` first, so it never moves the reader.
	const check = (pass: number) => nextFrame(() => {
		if (done) return;
		settledPass = pass;
		view.requestMeasure({
			key: scrollToRange,
			read(current) {
				return placed(boxOf(current), visibleRegion(current).band, quoteMargin);
			},
			write(onScreen) {
				if (done) return;
				if (onScreen) {
					// A table drawn after the initial jump still needs its target cell revealed sideways.
					if (steady === 0) widget?.reveal(view);
					steady += 1;
					if (steady < STEADY_CHECKS) { check(pass); return; }
					// Settled. From here a scroll is the reader's own, and their place is theirs to keep.
					listen('scroll');
					return;
				}
				steady = 0;
				if (pass >= MAX_SCROLL_PASSES) { stop(); return; }
				nextFrame(() => {
					if (done) return;
					jump();
					check(pass + 1);
				});
			},
		});
	});
	jump();
	check(0);
	watch?.observe(visibleRegion(view).scroller);
}
