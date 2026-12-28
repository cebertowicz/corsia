import { renderMarkdown } from '$lib/markdown';
import { ADDED, drawnRows } from './widget-blocks';

/** The class of the break drawn where a suggestion splits its table. */
const SPLIT = 'cm-suggestion-split';

/**
 * Whole lines a suggestion adds after one of a table's rows: the drawn row they follow, the rows they make, and the text that ends up
 * outside the table. `splits`: accepting them ends the table there, so the rows below stop being part of it.
 */
export interface AddedLines { after: number; last: boolean; rows: string[][]; rest: string; splits: boolean }

/**
 * What inserting `insert` at `at` (an offset into the table's `src`) adds, when it adds whole lines after a row; null when it
 * goes inside a line. The table's own renderer says which of the lines become rows, so this shows what accepting it gives: a
 * line right under a row is a row, and one after a blank line is not.
 */
export function addedLines(src: string, at: number, insert: string): AddedLines | null {
	const text = insert.replace(/\r\n?/g, '\n');
	const below = text.startsWith('\n') && (at === src.length || src[at] === '\n');
	if (!below && !(text.endsWith('\n') && src[at - 1] === '\n')) return null;
	const lines = (below ? text.slice(1) : text.slice(0, -1)).split('\n');
	const source = src.split('\n'), line = src.slice(0, below ? at : at - 1).split('\n').length - 1;
	const drawn = document.createElement('template');
	drawn.innerHTML = renderMarkdown([...source.slice(0, 2), ...lines].join('\n'));
	const rows = [...drawn.content.querySelector('table')?.rows ?? []].slice(1).map((row) => [...row.cells].map((cell) =>
		cell.textContent?.trim() || [...cell.querySelectorAll('img')].map((img) => img.alt).join(' ')));
	// The delimiter line is not drawn, so body row `i` is line `i + 1`.
	const last = line === source.length - 1;
	return { after: Math.max(0, line - 1), last, rows, rest: lines.slice(rows.length).join('\n').trim(), splits: !last && rows.length < lines.length };
}

/**
 * Draws added lines in the table's widget `el`: a row for each row they make, below the row they follow, and the rest below the
 * table, or as a break across the table when it splits it, with or without text of its own. Several suggestions after one row keep the order they are drawn in.
 * `inserted` draws suggested text and `own` marks an element as the suggestion's. Hidden from screen readers, as every drawn insert is: the card carries it.
 */
export function drawAddedLines(el: HTMLElement, { after, rows, rest, splits }: AddedLines, inserted: (text: string) => HTMLElement, own: (added: HTMLElement) => void) {
	const table = el.querySelector('table');
	if (!table) return;
	const next = drawnRows(table)[after + 1];
	const add = <T extends HTMLElement>(added: T): T => {
		added.classList.add(ADDED);
		added.setAttribute('aria-hidden', 'true');
		own(added);
		return added;
	};
	const addRow = (cells: string[]) => {
		const row = add(document.createElement('tr'));
		for (const text of cells) {
			const cell = row.insertCell();
			if (text) cell.append(inserted(text));
		}
		if (next) next.before(row);
		else (table.tBodies[0] ?? table.appendChild(add(document.createElement('tbody')))).append(row);
		return row;
	};
	rows.forEach(addRow);
	if (splits) {
		const gap = addRow([rest]);
		gap.classList.add(SPLIT);
		gap.cells[0].colSpan = table.rows[0].cells.length;
	} else if (rest) add(el.appendChild(document.createElement('div'))).append(inserted(rest));
}
