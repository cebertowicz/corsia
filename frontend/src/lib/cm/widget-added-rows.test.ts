import { afterEach, describe, expect, it, vi } from 'vitest';
import { EditorState } from '@codemirror/state';
import { EditorView } from '@codemirror/view';
import { forceParsing } from '@codemirror/language';
import { markdown } from '@codemirror/lang-markdown';
import { GFM } from '@lezer/markdown';
import { commentRanges, setCommentRanges, type CommentRange } from './comment-marks';
import { markdownLivePreview } from './markdown-live';
import { pendingCommentMark } from './pending-comment-mark';
import { cellElement, tableRowAt, tableRowAtHeight } from './widget-blocks';
import { cellClicked } from './widget-cell-click';
import { commentRail } from './comment-rail';
import { widgetTarget } from './widget-scroll';
import { cardQuoteLabel } from './widget-cells';
import { widgetComments } from './widget-comments';

const TABLE = '| Item | Owner |\n|---|---|\n| Alpha | Dana |\n| Bravo | Eli |';
const DOC = `intro\n\n${TABLE}\n\nafter\n`;
const FROM = DOC.indexOf('| Item'), END = FROM + TABLE.length, ALPHA_END = DOC.indexOf('| Bravo') - 1;

/** An open insertion after the text ending at `at`, as the document viewer hands it to the editor. */
const added = (id: string, at: number, insert: string, focused = false): CommentRange =>
	({ id, from: at, to: at, focused, suggestion: { quote: '', insert, color: '#3366cc', inline: true } });

function open(onFocus = vi.fn()) {
	const view = new EditorView({ state: EditorState.create({ doc: DOC, extensions: [
		markdown({ extensions: GFM }), markdownLivePreview, commentRanges, pendingCommentMark, commentRail, widgetComments({ onSelect: vi.fn(), onFocus }),
	] }), parent: document.body });
	if (!forceParsing(view, view.state.doc.length, 1_000)) throw new Error('markdown parser did not finish');
	return { view, onFocus, table: () => view.contentDOM.querySelector<HTMLElement>('.cm-md-table')! };
}
const inserts = (el: Element) => [...el.querySelectorAll<HTMLElement>('.cm-suggestion-insert')].map((insert) => insert.dataset.insert);
/** Every drawn row in order: its own words, or what is suggested for it. */
const rows = (el: HTMLElement) => [...el.querySelector('table')!.rows].map((row) => [...row.cells].map((cell) => cell.textContent || inserts(cell).map((text) => `+${text}`).join('')).join(' | '));
async function draw(ranges: CommentRange[]) {
	const opened = open();
	const before = opened.table().innerHTML;
	opened.view.dispatch({ effects: setCommentRanges.of(ranges) });
	await vi.waitFor(() => expect(opened.table().querySelector('.cm-suggestion-insert')).not.toBeNull());
	return { ...opened, before };
}

afterEach(() => document.body.replaceChildren());

describe('text suggested after a row of a rendered table', () => {
	it('draws a suggested row as a row at the end of the table', async () => {
		const { table } = await draw([added('a', END, '\n| Charlie | **Fay** |')]);
		expect(rows(table())).toEqual(['Item | Owner', 'Alpha | Dana', 'Bravo | Eli', '+Charlie | +Fay']);
	});

	it('draws a line right under the last row where accepting it puts it: in a new row', async () => {
		const { table } = await draw([added('a', END, '\nA new line.')]);
		expect(rows(table()).slice(3)).toEqual(['+A new line. | ']);
	});

	it('draws text after a blank line below the table, not in it', async () => {
		const { table } = await draw([added('a', END, '\n| Charlie | Fay |\n\nA new paragraph.')]);
		expect(rows(table()).slice(3)).toEqual(['+Charlie | +Fay']);
		const below = table().lastElementChild!;
		expect(below.closest('table')).toBeNull();
		expect(inserts(below)).toEqual(['A new paragraph.']);
	});

	it('draws a break across the table where accepting it ends the table', async () => {
		const split = async (insert: string, at = ALPHA_END) => {
			const { table } = await draw([added('a', at, insert)]);
			const all = [...table().querySelector('table')!.rows], gap = all.findIndex((row) => row.classList.contains('cm-suggestion-split'));
			document.body.replaceChildren();
			return gap < 0 ? null : { gap, columns: all[gap].cells.length, span: all[gap].cells[0].colSpan, says: inserts(all[gap]) };
		};
		expect(await split('\n\nA new paragraph.')).toEqual({ gap: 2, columns: 1, span: 2, says: ['A new paragraph.'] });
		expect(await split('\n| First | 1 |\n\nA new paragraph.')).toEqual({ gap: 3, columns: 1, span: 2, says: ['A new paragraph.'] });
		expect(await split('\n| First | 1 |\n')).toEqual({ gap: 3, columns: 1, span: 2, says: [] });
		expect(await split('\n| First | 1 |')).toBeNull();
		expect(await split('\n| First | 1 |\n\nA new paragraph.', END)).toBeNull();
	});

	it('draws a row between two rows, and two suggestions after one row in their order', async () => {
		const { table } = await draw([added('a', ALPHA_END, '\n| First | 1 |'), added('b', ALPHA_END, '\n| Second | 2 |')]);
		expect(rows(table())).toEqual(['Item | Owner', 'Alpha | Dana', '+First | +1', '+Second | +2', 'Bravo | Eli']);
	});

	it('draws a row whose line break comes after it', async () => {
		const { table } = await draw([added('a', ALPHA_END + 1, '| First | 1 |\n')]);
		expect(rows(table())).toEqual(['Item | Owner', 'Alpha | Dana', '+First | +1', 'Bravo | Eli']);
	});

	it('draws words added inside a cell after the words they follow', async () => {
		const { table } = await draw([added('a', DOC.indexOf('Dana') + 4, ' Smith')]);
		const cell = table().querySelector('table')!.rows[1].cells[1];
		expect(cell.lastElementChild!.className).toContain('cm-suggestion-insert');
		expect(inserts(cell)).toEqual([' Smith']);
	});

	it('marks the row while its card is focused, and leaves the table as it was once the suggestion is decided', async () => {
		const { view, table, before } = await draw([added('a', END, '\n| Charlie | Fay |', true)]);
		expect(table().querySelectorAll('.cm-suggestion-focus')).toHaveLength(2);
		view.dispatch({ effects: setCommentRanges.of([]) });
		await vi.waitFor(() => expect(table().querySelector('.cm-suggestion-insert')).toBeNull());
		expect(table().innerHTML).toBe(before);
	});

	it('opens its card on a click anywhere in the row, and never a cell to edit', async () => {
		const { view, table, onFocus } = await draw([added('a', END, '\n| Charlie | |')]);
		const empty = table().querySelector('table')!.rows[3].cells[1];
		expect(cellClicked(view, empty, { x: 0, y: 0 })).toBeNull();
		empty.dispatchEvent(new MouseEvent('click', { bubbles: true }));
		expect(onFocus).toHaveBeenCalledWith(['a'], expect.anything(), expect.anything());
	});

	it('keeps every lookup of a drawn row on the source row it is drawn from', async () => {
		const { view, table } = await draw([added('a', ALPHA_END, '\n| First | 1 |')]);
		const bravo = [...table().querySelectorAll('td')].find((cell) => cell.textContent === 'Bravo')!;
		expect(cellElement(table(), { row: 2, col: 0 })).toBe(bravo);
		const place = vi.spyOn(bravo.parentElement!, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 90, 100, 30));
		expect(tableRowAt(view, table(), DOC.indexOf('Bravo'))).toMatchObject({ index: 2, rect: { top: 90 } });
		expect(tableRowAtHeight(view, table(), 100)?.pos).toBe(DOC.indexOf('| Bravo'));
		place.mockRestore();
	});

	it('is placed by the rows it adds, not by the row above them, for its card, its sheet and a jump to it', async () => {
		const boxes = vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
			const row = this.closest('tr');
			return row ? new DOMRect(0, 100 * row.rowIndex, 300, 100) : new DOMRect(0, 0, 300, 0);
		});
		const { view } = await draw([
			{ id: 'plain', from: DOC.indexOf('| Alpha'), to: ALPHA_END },
			added('a', ALPHA_END, '\n| First | 1 |\n| Second | 2 |'), added('b', ALPHA_END, '\n| Third | 3 |'), added('word', DOC.indexOf('Eli') + 3, ' Smith'),
		]);
		const box = (id: string, at = ALPHA_END) => { const now = widgetTarget(view, at, id)!.box(view)!; return [now.top, now.bottom]; };
		expect([box('plain'), box('a'), box('b'), box('word', DOC.indexOf('Eli'))]).toEqual([[100, 200], [200, 400], [400, 500], [500, 600]]);
		const rail = () => [...view.dom.querySelectorAll<HTMLElement>('.cm-comment-line')].map((line) => [line.dataset.commentIds, line.style.top]);
		await vi.waitFor(() => { view.requestMeasure(); view.dispatch({ effects: setCommentRanges.of([...view.state.field(commentRanges)]) }); expect(rail()).toEqual([['plain', '100px'], ['a', '200px'], ['b', '400px'], ['word', '500px']]); });
		boxes.mockRestore();
	});
});

describe("the card's label for text suggested after a table row", () => {
	const state = EditorState.create({ doc: DOC, extensions: [markdown({ extensions: GFM })] });
	const label = (row: string, insert: string) => cardQuoteLabel(state, DOC.indexOf(row), DOC.indexOf(row) + row.length, row, insert);

	it('says where it goes, never which cells it quotes', () => {
		expect(label('| Bravo | Eli |', '\nA new line.')).toBe('After the last row');
		expect(label('| Bravo | Eli |', '\n\nA new paragraph.')).toBe('After the table');
		expect(label('| Alpha | Dana |', '\n| First | 1 |')).toBe('After “Alpha”');
	});

	it('says when accepting it splits the table', () => {
		expect(label('| Alpha | Dana |', '\n\nA new paragraph.')).toBe('Splits the table after “Alpha”');
		expect(label('| Alpha | Dana |', '\n| First | 1 |\n')).toBe('Splits the table after “Alpha”');
		expect(label('| Bravo | Eli |', '\n| Charlie | Fay |\n\nA new paragraph.')).toBe('After the last row');
	});

	it('names a row by its place when its first cell is empty', () => {
		const doc = '| | Owner |\n|---|---|\n| | Dana |\n| Bravo | Eli |';
		const blank = EditorState.create({ doc, extensions: [markdown({ extensions: GFM })] });
		const after = (row: string) => cardQuoteLabel(blank, doc.indexOf(row), doc.indexOf(row) + row.length, row, '\n| First | 1 |');
		expect(after('|---|---|')).toBe('After the header row');
		expect(after('| | Dana |')).toBe('After row 1');
	});

	it('keeps the cell label for a change to the row and for words added inside a cell', () => {
		expect(cardQuoteLabel(state, DOC.indexOf('| Bravo'), END, '| Bravo | Eli |')).toBe('2 cells, from “Bravo”');
		expect(label('Dana', ' Smith')).toBe('“Dana” · Alpha, Owner');
	});
});
