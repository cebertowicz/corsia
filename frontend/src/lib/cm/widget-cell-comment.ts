import { StateEffect, StateField, type EditorState, type Range } from '@codemirror/state';
import { Decoration, EditorView, WidgetType, type DecorationSet } from '@codemirror/view';
import { blockRange, cellElement, cellLookup, drawnTableAt, widgetOf } from './widget-blocks';
import { CELL_EDITOR, cellAtSpan, cellSource, openCellState, type OpenCell } from './widget-cell-state';
import { tableCells, widgetCommentLabel } from './widget-cells';
import { imageOnlyCell } from './widget-cell-images';
import { imageContext } from './markdown-image';
import { heldText, heldToSource, sourceToHeld } from './widget-cell-row';
import { cellTextRange, markClasses, suggestionInsert, type CellSuggestion, type Mark } from './widget-paint';
import { colourStyle } from './suggestion-marks';
import { OFFER_GAP, OFFER_ROOM, offerPlace } from './offer-place';
import { rowsBox, selectionIn } from './widget-selection';
import { acrossColumn } from './comment-anchor-geometry';
import type { WidgetSelection } from './widget-selection-types';

/**
 * The comment and suggestion marks inside the open cell's text, as that editor's own decorations: the cell's drawn content is
 * the editor while it is open, so the paint pass (`widget-paint.ts`) leaves it alone and writes them here instead, with the
 * same classes it paints a closed cell with. Between paints they follow the cell's typing.
 */
const setCellMarks = StateEffect.define<DecorationSet>();
export const cellMarksField = StateField.define<DecorationSet>({
	create: () => Decoration.none,
	update: (marks, tr) => tr.effects.find((effect) => effect.is(setCellMarks))?.value ?? marks.map(tr.changes),
	provide: (field) => EditorView.decorations.from(field)
});

class SuggestionInsert extends WidgetType {
	constructor(readonly mark: Mark, readonly suggestion: CellSuggestion) { super(); }
	eq(other: SuggestionInsert) { return JSON.stringify([this.mark, this.suggestion]) === JSON.stringify([other.mark, other.suggestion]); }
	toDOM() { return suggestionInsert(this.mark, this.suggestion); }
}

/** A decoration set as its ranges, in order, for comparing what an editor holds with what it should. */
const rangesOf = (set: DecorationSet) => {
	const out: [number, number, unknown][] = [];
	for (const cursor = set.iter(); cursor.value; cursor.next()) out.push([cursor.from, cursor.to, cursor.value.spec]);
	return JSON.stringify(out);
};

/**
 * Writes the marks of `marks` that lie inside the open cell's text into its editor; a mark over the whole cell, or across
 * cells, stays the cell's own (`paintTable`). Only a change is sent: the marks already follow typing, and a transaction the
 * editor does not need drops the Enter a phone holds back for a frame (CodeMirror's Android key handling).
 */
export function paintOpenCell(view: EditorView, marks: Mark[]) {
	const cell = view.state.field(openCellState, false);
	const el = cell && view.dom.querySelector<HTMLElement>(`${CELL_EDITOR} .cm-editor`);
	const inner = el && EditorView.findFromDOM(el);
	if (!cell || !inner) return;
	const source = cellSource(view.state, cell), held = heldText(source, inner.state.doc.toString());
	const start = cell.from + held.base, end = cell.from + heldToSource(held, held.text.length);
	const at = (pos: number) => sourceToHeld(source, held, pos - cell.from);
	const ranges: Range<Decoration>[] = [];
	for (const mark of marks) {
		if (mark.from < cell.from || mark.to > cell.to || (mark.from <= start && mark.to >= end && !mark.suggestion)) continue;
		const from = at(mark.from), to = at(mark.to);
		if (from > to || (from === to && (!mark.suggestion || mark.suggestion.insert.startsWith('\n')))) continue;
		const suggestion = mark.suggestion;
		const attributes: Record<string, string> = suggestion
			? { class: ['cm-suggestion-del', ...(mark.kind === 'focused' ? ['cm-suggestion-focus'] : [])].join(' '), style: colourStyle(suggestion.color), 'data-suggestion-id': mark.id }
			: { class: markClasses(mark.kind).join(' '), ...(mark.kind === 'pending' ? {} : { 'data-comment-ids': mark.id }) };
		if (from < to) ranges.push(Decoration.mark({ attributes }).range(from, to));
		if (suggestion) ranges.push(Decoration.widget({ widget: new SuggestionInsert(mark, suggestion), side: 1 }).range(to));
	}
	const next = Decoration.set(ranges, true);
	if (rangesOf(inner.state.field(cellMarksField)) === rangesOf(next)) return;
	inner.dispatch({ effects: setCellMarks.of(next) });
}

/**
 * A textless cell (an empty one, or one that draws only images) has no text to select, so while its editor is open and still
 * textless the Comment offer is raised for it without a selection. An empty cell's offer is the whole cell's, as it is for a tap
 * on an empty cell of a document that can't be edited. A cell drawing only images (a status badge) is offered on those images'
 * markdown, as a press beside them is. The first character typed makes it a cell with text, where a comment starts from selected
 * text as anywhere else; making the cell textless again brings the offer back.
 */

/** The markdown of the images an open cell draws when it draws no text, as document offsets; null otherwise. */
function openCellImages(state: EditorState, cell: OpenCell): { from: number; to: number } | null {
	const context = state.facet(imageContext)();
	const images = context ? imageOnlyCell(cellSource(state, cell), context.docPath) : null;
	return images && { from: cell.from + images.from, to: cell.from + images.to };
}

/** The open cell while it is textless (empty, or drawing only images), or null: no cell open, or the open one has text. */
export function textlessOpenCell(state: EditorState) {
	const cell = state.field(openCellState, false) ?? null;
	return cell && (cellSource(state, cell).trim() === '' || openCellImages(state, cell)) ? cell : null;
}

/** Which textless cell is open, as a key that changes when another cell opens, so a move between textless cells raises the offer again. */
export const textlessCellKey = (state: EditorState) => {
	const cell = textlessOpenCell(state);
	return cell ? `${cell.tableFrom}:${cell.row}:${cell.col}` : null;
};

/**
 * The selection the Comment offer is raised for while a cell is textless; null otherwise. The cell is the open one, or, in
 * Reading, which opens no input, the drawn cell `drawn`. For an empty cell it is the
 * whole cell, placed on that cell: centred vertically in it, with its right end at the cell's right edge (beside or below the
 * table when the cell is too narrow). For a cell drawing only images it is those images' markdown, placed beside or below the
 * table so it covers none of them. Its one writer is the editor's own selection flow (`selectionOffer`), which raises it for a
 * caret there and clears it once the cell has text; the widget comment flow reads only selections drawn inside a widget, and
 * Reading's tap on a drawn cell asks here with that cell. Both paths use `selectionIn` as the sole source mapper.
 */
export function textlessCellSelection(view: EditorView, drawn?: HTMLTableCellElement): WidgetSelection | null {
	const { state } = view;
	let cell: OpenCell | null, widget: HTMLElement | null, td: HTMLTableCellElement | null;
	if (drawn) {
		widget = widgetOf(view, drawn);
		const block = widget && blockRange(view, widget);
		// The drawn cell's source span, not its rendered text: an empty cell has none to read, and an image-only one is textless.
		const cellAt = widget && cellLookup(widget);
		const span = cellAt && block && tableCells(state.sliceDoc(block.from, block.to)).find((candidate) => cellAt(candidate) === drawn);
		cell = block && span ? cellAtSpan(block.from, span) : null;
		if (cell && cellSource(state, cell).trim() !== '' && !openCellImages(state, cell)) cell = null;
		td = drawn;
	} else {
		cell = textlessOpenCell(state);
		widget = cell && drawnTableAt(view, cell.tableFrom);
		td = widget && cell ? cellElement(widget, cell) : null;
	}
	if (!cell || !widget || !td) return null;
	const images = openCellImages(state, cell);
	let raised: WidgetSelection | null;
	if (images) {
		// The cell's source stands in for its drawn images, so they are read from it by the same test a press beside
		// the drawn images uses (`imageOnlyCell`), and labelled by the one shared function.
		const { from, to } = images, text = state.sliceDoc(from, to);
		raised = { from, to, text, top: 0, left: 0, above: true, inWidget: true, label: () => widgetCommentLabel(state, from, to, text) ?? undefined, anchor: () => rowsBox(widget, [td]) };
	} else {
		// The same range a tap on an empty cell selects: the cell's contents, which for an empty cell is a caret at its start.
		const range = document.createRange();
		range.selectNodeContents(td);
		if (!range.collapsed) range.collapse(true);
		raised = selectionIn(view, widget, range);
	}
	if (!raised) return null;
	// That caret's own box has no size, so the offer is placed on the cell's box, the one its open editor is laid over. An empty
	// cell holds no text for it to cover: it sits inside the cell, at its far end, away from the caret at the start.
	// A cell too narrow to hold it (a phone's last column), or one whose images it would cover, puts it beside or below the table,
	// as the offer for selected text goes.
	const box = td.getBoundingClientRect();
	if (images || box.width < OFFER_ROOM) return { ...raised, above: false, ...offerPlace(view, cell.tableFrom, box) };
	return { ...raised, above: false, exact: true, end: true, top: (box.top + box.bottom) / 2, left: box.right - OFFER_GAP };
}

/**
 * The open cell's own editor and where a document position in the cell sits in its content, when `from`..`to` lies in that
 * cell; null otherwise. The table hides the cell's source in the document, so its text is measured in that editor, as prose
 * is in the document's.
 */
export function openCellText(view: EditorView, from: number, to: number): { inner: EditorView; at: (pos: number) => number } | null {
	const cell = view.state.field(openCellState, false);
	if (!cell || from < cell.from || to > cell.to) return null;
	const el = view.dom.querySelector<HTMLElement>(`${CELL_EDITOR} .cm-editor`);
	const inner = el && EditorView.findFromDOM(el);
	if (!inner) return null;
	const source = cellSource(view.state, cell), held = heldText(source, inner.state.doc.toString());
	return { inner, at: (pos) => sourceToHeld(source, held, pos - cell.from) };
}

type Extent = { top: number; bottom: number };
/** The vertical extent of `boxes`, or null when there are none. */
const extent = (boxes: Extent[]): Extent | null =>
	boxes.length ? { top: Math.min(...boxes.map((b) => b.top)), bottom: Math.max(...boxes.map((b) => b.bottom)) } : null;

/**
 * The box a comment's composer is anchored to for a range inside one table cell, as for prose (`rowsOf`): the lines its text
 * is drawn on, out to the text column's edge or the table's, whichever is further. Its lines are read off the open cell's
 * editor; once the cell closes, off the draft's mark drawn in the cell; failing both, the cell. Null outside a table cell.
 */
export function cellTextRows(view: EditorView, from: number, to: number): DOMRect | null {
	const widget = drawnTableAt(view, from), block = widget && blockRange(view, widget);
	if (!widget || !block || to > block.to) return null;
	const cell = tableCells(view.state.sliceDoc(block.from, block.to))
		.find((s) => from - block.from >= s.rawFrom && to - block.from <= s.rawTo);
	const td = cell && cellElement(widget, cell);
	if (!td) return null;
	const open = openCellText(view, from, to);
	const ends = open ? [open.inner.coordsAtPos(open.at(from), 1), open.inner.coordsAtPos(open.at(to), 1)] : [];
	const drawn = open ? null : cellTextRange(td, view.state.sliceDoc(block.from, block.to), cell, from - block.from, to - block.from);
	const lines = (ends.every(Boolean) ? extent(ends as Extent[]) : null) ?? extent(drawn ? [...drawn.getClientRects()] : []) ?? extent([td.getBoundingClientRect()])!;
	return acrossColumn(view, lines.top, lines.bottom, widget.getBoundingClientRect().right);
}
