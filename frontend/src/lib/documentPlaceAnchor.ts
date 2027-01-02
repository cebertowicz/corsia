import type { EditorView } from '@codemirror/view';
import { drawnTableAt, tableRowAt, tableRowAtHeight } from '$lib/cm/widget-blocks';
import { frameTop } from '$lib/documentPlaceFrame';

/** How far below the frame edge the line block holding `from` starts, or inside a drawn table the row holding it. */
export function placeTop(view: EditorView, from: number): number {
	const pos = Math.min(from, view.state.doc.length), block = view.lineBlockAt(pos), table = drawnTableAt(view, pos);
	const row = table && tableRowAt(view, table, pos);
	return (row ? row.rect.top : view.documentTop + block.top) - frameTop(view);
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
