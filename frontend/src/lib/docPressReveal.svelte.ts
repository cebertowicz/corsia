import type { EditorView } from '@codemirror/view';
import { pressSpan } from '$lib/cm/comment-marks';
import { spanToShown } from '$lib/cm/stored-text';
import { visibleRegion } from '$lib/cm/visible-region';
import { releasePlace } from '$lib/documentReadingPlace';
import { giveBackRoom, keepTextClear, sheetRaised, type SheetMove } from '$lib/sheetClearance';

type Span = { from: number; to: number };
type Scroll = { from: number; to: number; origin: 'draft' };

/**
 * Keeps the text a comment card was opened from in the band above a phone's sheet. `notePress` records the pressed spot when it lies on
 * the thread's text, else where the thread begins (a table cell has no spot of its own); `revealCard` caps the sheet above that text
 * and puts the text there (`placeAboveSheet`, as the chat transcript does); `revealDraft` keeps a draft's text above the phone draft sheet.
 * Call it from a component's setup.
 */
export function createPressReveal(deps: {
	highlights: () => (Span & { id: string })[];
	view: () => EditorView | undefined;
	coveredBySheet: (from: number, opening: boolean) => boolean | undefined;
	scrollTo: (to: Scroll) => void;
	draft: () => Span | null | undefined;
	sheetUp: () => boolean;
}) {
	let pressedAt = $state<number | null>(null);
	let pressedRange = $state<Span | null>(null);
	let placed: HTMLElement | null = null;
	// Once the sheet is gone: gives back the room a reveal added below the document, and forgets the press, so a comment opened another way (a saved draft) is not placed from an old one.
	$effect(() => { if (deps.sheetUp()) return; pressedAt = null; pressedRange = null; if (placed) giveBackRoom(placed); placed = null; });
	return {
		notePress(ids: string[], click?: MouseEvent) {
			const view = deps.view(), held = deps.highlights().find((h) => h.id === ids[0]);
			// A highlight is held in the document's own text; the press is where the reader tapped in what the editor draws.
			const range = held && view ? spanToShown(view.state, held) : null;
			const at = click && click.detail !== 0 ? view?.posAtCoords({ x: click.clientX, y: click.clientY }, false) : null;
			pressedAt = range ? (at != null && at >= range.from && at <= range.to ? at : range.from) : null;
			pressedRange = range ? { from: range.from, to: range.to } : null;
		},
		/** The sheet rises only as far as leaves the pressed highlight above it (up to three lines of it, else the pressed line), and the document puts that text there. A sheet the reader pulled up moves nothing. */
		revealCard(move: SheetMove, panel: HTMLElement | null) {
			if (sheetRaised(panel)) return;
			const at = pressedAt, range = pressedRange, view = deps.view();
			const span = at !== null && range && view ? pressSpan(view, range, at) : null;
			if (!span || !view || !panel) return;
			const { scroller } = visibleRegion(view);
			placed = scroller;
			keepTextClear(panel, move, scroller, span, span.regionTop, true);
			// The reader's place is taken again from where this leaves them, not held where the document was.
			if (move.cause !== 'content') releasePlace(view);
		},
		/** The phone draft sheet covers the editor's lower part: keep the draft's text where the band above the sheet shows it, on open and once a movement covers it. */
		revealDraft(move: SheetMove) {
			const draft = deps.draft(), opening = move.cause === 'open';
			// What the sheet holds never moves the page; `coveredBySheet` still sees it, so the next movement is judged from here.
			if (draft && move.cause === 'content') { deps.coveredBySheet(draft.from, false); return; }
			if (draft && (deps.coveredBySheet(draft.from, opening) ?? opening)) deps.scrollTo({ from: draft.from, to: draft.to, origin: 'draft' });
		},
	};
}
