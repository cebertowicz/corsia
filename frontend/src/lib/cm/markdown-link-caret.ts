import { syntaxTree } from '@codemirror/language';
import { type ChangeSet, EditorSelection, EditorState, Prec, Transaction, type Extension, type SelectionRange } from '@codemirror/state';
import { EditorView, runScopeHandlers } from '@codemirror/view';
import type { SyntaxNode } from '@lezer/common';
import { hiddenSyntax } from './markdown-hidden';
import { renderableImage } from './markdown-image';
import { showAutolinkMarks } from './markdown-link';
import { CELL_SYNC, cellWrite } from './widget-cell-state';

/**
 * A link's address and marks are hidden, so every place in them is one spot on screen. This keeps the caret, a pressed
 * selection and a delete from stopping part-way through them, where typed words vanish and a delete breaks the link unseen.
 */

/**
 * A stretch of a link's markdown where typed text would be lost or break the link: what `markdown-live.ts` hides, and the space
 * and quote it draws between an address and its title. `opens` is the one before the name; `bare` is an `<address>`'s.
 */
type Held = { from: number; to: number; link: SyntaxNode; opens: boolean; bare: boolean };

/** The held stretches of a link, or of a picture or `<address>` drawn as one: before its name, and after it, in two parts around a title. */
function heldParts(state: EditorState, link: SyntaxNode): Held[] {
	const bare = link.name === 'Autolink';
	if (bare ? state.facet(showAutolinkMarks) : link.name !== 'Link' && link.name !== 'Image') return [];
	// A drawn picture's markdown is one unit to the caret and to a delete already (`markdown-image.ts`).
	if (link.name === 'Image' && renderableImage(state, link)) return [];
	const marks = link.getChildren('LinkMark'), close = bare ? 1 : marks.findIndex((mark) => state.sliceDoc(mark.from, mark.to) === '(') - 1;
	if (close < 1 || !marks[close]) return [];
	const part = (from: number, to: number, opens = false): Held => ({ from, to, link, opens, bare });
	const before = part(link.from, marks[0].to, true), name = marks[close].from, title = link.getChild('LinkTitle');
	return title ? [before, part(name, title.from + 1), part(title.to - 1, link.to)] : [before, part(name, link.to)];
}

/** Where something is on screen from `from` to `to`: each character drawn that is not a space, and each drawn picture. */
function drawnPlaces(state: EditorState, from: number, to: number): number[] {
	const hidden: Array<{ from: number; to: number }> = [], places: number[] = [], text = state.sliceDoc(from, to);
	syntaxTree(state).iterate({
		from, to,
		enter: (node) => {
			// The walk also visits what only touches the stretch, such as a picture right beside a link.
			if (node.from >= to || node.to <= from) return false;
			if (node.name === 'Image' && renderableImage(state, node.node)) {
				if (node.from >= from) places.push(node.from);
				hidden.push({ from: node.from, to: node.to });
				return false;
			}
			const syntax = hiddenSyntax(state, node);
			if (syntax) hidden.push(syntax);
			hidden.push(...heldParts(state, node.node));
		},
	});
	let at = from;
	for (const part of [...hidden.sort((a, b) => a.from - b.from), { from: to, to }]) {
		for (; at < Math.min(part.from, to); at++) if (text[at - from].trim()) places.push(at);
		at = Math.max(at, part.to);
	}
	return places;
}

/** The held stretch beside or around `at` that `test` picks. */
function heldAt(state: EditorState, at: number, test: (part: Held) => boolean): Held | undefined {
	for (const side of [-1, 1] as const) {
		for (let node: SyntaxNode | null = syntaxTree(state).resolveInner(at, side); node; node = node.parent) {
			const part = heldParts(state, node).find(test);
			if (part) return part;
		}
	}
	return undefined;
}

const around = (state: EditorState, at: number) => heldAt(state, at, (part) => part.from < at && at < part.to);
/** The stretch after a name or title that starts, or ends, at `at`. */
const closingFrom = (state: EditorState, at: number) => heldAt(state, at, (part) => !part.opens && part.from === at);
const closingTo = (state: EditorState, at: number) => heldAt(state, at, (part) => !part.opens && part.to === at);

/** The nearest place before or after `at` with no held stretch between it and the text drawn on that side, or inside a link with nothing drawn, for a delete to take. */
function drawnFrom(state: EditorState, at: number, dir: -1 | 1): number {
	for (let part; (part = heldAt(state, at, (p) => (dir < 0 ? p.to : p.from) === at)); at = dir < 0 ? part.from : part.to) {
		if (part.opens === dir < 0 && !drawnPlaces(state, part.link.from, part.link.to).length) break;
	}
	return at;
}

/** Where a press leaves the selection: after the link for a caret, and for a drag, on the drawn side of each address it touches. */
function pressed(state: EditorState, range: SelectionRange): SelectionRange {
	const { anchor, head, goalColumn } = range;
	const outside = (at: number) => { const part = around(state, at); return part?.opens ? part.from : at; };
	const from = outside(range.from), to = outside(range.to);
	const start = around(state, from) ?? closingFrom(state, from), first = start?.to ?? from;
	if (range.empty) return EditorSelection.cursor(first, 0, undefined, goalColumn);
	const end = around(state, to) ?? closingTo(state, to) ?? closingFrom(state, to);
	const last = !end ? to : from <= end.link.from ? end.to : Math.min(to, end.from);
	if (first >= last) return EditorSelection.cursor(first, 0, undefined, goalColumn);
	return anchor < head ? EditorSelection.range(first, last, goalColumn) : EditorSelection.range(last, first, goalColumn);
}

/** Where a key, or a caret the editor sets, comes to rest: past a held stretch, on the side it was heading for. */
function stepped(state: EditorState, next: SelectionRange): SelectionRange {
	// Beside `<address>` there is no name to add to: words typed before its hidden `>` would go into the address.
	const bare = next.empty ? closingFrom(state, next.head) : undefined;
	const held = around(state, next.head) ?? (bare?.bare ? bare : undefined), was = state.selection.main.head;
	if (!held) return next;
	// End on a caret already after the link lands in the address again: the editor marks a caret that came forwards with a negative side.
	const back = was > next.head && was <= held.to && next.assoc >= 0, head = !back ? held.to : held.bare ? held.from - 1 : held.from;
	return next.empty ? EditorSelection.cursor(head, 0, undefined, next.goalColumn) : EditorSelection.range(next.anchor, head, next.goalColumn);
}

/**
 * The caret is moved as it arrives, not the text as it is typed: a phone keyboard composes a word in place, and moving the
 * text under it writes the word twice. An edit's own caret is left alone, so an address being typed by hand is not interrupted;
 * in a table cell that caret arrives again by itself, when the cell and the document are brought in step.
 */
const caretOutsideAddress = EditorState.transactionFilter.of((tr) => {
	if (!tr.selection || tr.docChanged || tr.selection.ranges.length > 1 || tr.isUserEvent(CELL_SYNC)) return tr;
	const next = tr.selection.main, byPress = tr.isUserEvent('select.pointer');
	if (!next.empty && !tr.isUserEvent('select')) return tr;
	const selection = (byPress ? pressed : stepped)(tr.startState, next);
	return selection.eq(next) ? tr : [tr, { selection: EditorSelection.create([selection]) }];
});

/** The parts of a range a reader's edit takes: all of each link in `goes`, and nothing of any other link's address or marks. */
function withoutHeld(state: EditorState, from: number, to: number, goes: SyntaxNode[] = []): Array<{ from: number; to: number }> {
	const whole = new Set<number>(), held: Held[] = [], taken: Array<{ from: number; to: number }> = [];
	let start = from, end = to;
	for (const link of goes) {
		if (link.from >= to || link.to <= from) continue;
		whole.add(link.from);
		start = Math.min(start, link.from);
		end = Math.max(end, link.to);
	}
	syntaxTree(state).iterate({ from: start, to: end, enter: ({ node }) => {
		const parts = heldParts(state, node);
		// No two links, pictures or addresses start at one place. What is inside one that goes, goes with it.
		if (parts.length && whole.has(node.from)) return false;
		held.push(...parts);
	} });
	let at = start;
	for (const part of held.sort((a, b) => a.from - b.from)) {
		if (Math.min(part.from, end) > at) taken.push({ from: at, to: Math.min(part.from, end) });
		at = Math.max(at, Math.min(part.to, end));
	}
	if (at < end) taken.push({ from: at, to: end });
	return taken;
}

/**
 * The links a reader's edit takes whole: those it reached with nothing left that was on screen before it and still is after it.
 * `set` is the edit with every address kept, and `after` the text it leaves, so what is hidden there is read from the links as they then are.
 */
function leftUnseen(before: EditorState, after: EditorState, set: ChangeSet, reached: SyntaxNode[]): SyntaxNode[] {
	const start = Math.min(...reached.map((link) => link.from)), end = Math.max(...reached.map((link) => link.to)), still = new Set<number>();
	set.iterGaps((was, now, length) => {
		const from = Math.max(was, start), to = Math.min(was + length, end);
		if (from < to) for (const at of drawnPlaces(after, from - was + now, to - was + now)) still.add(at - now + was);
	});
	const left = drawnPlaces(before, start, end).filter((at) => still.has(at));
	return reached.filter((link) => !left.some((at) => link.from <= at && at < link.to));
}

/**
 * A delete, or typing over a selection, never takes part of an address: it takes the whole link or leaves the address as it is.
 * A word being composed can be emptied on its way to the next letter, so that keeps the link as typing over its name does.
 */
const addressKeptWhole = EditorState.transactionFilter.of((tr) => {
	const state = tr.startState, { main } = state.selection;
	// A cell's editor has already kept its addresses whole by the time its text is written to the document.
	if (!tr.docChanged || !(tr.isUserEvent('delete') || tr.isUserEvent('input')) || tr.annotation(cellWrite)) return tr;
	// An address being typed by hand can be corrected by hand.
	if (main.empty && around(state, main.head)) return tr;
	type Edit = { from: number; to: number; insert?: typeof tr.newDoc };
	const reached: SyntaxNode[] = [], edits: Edit[] = [], composing = tr.isUserEvent('input.type.compose');
	tr.changes.iterChanges((from, to, _newFrom, _newTo, insert) => {
		edits.push({ from, to, insert });
		if (from < to) syntaxTree(state).iterate({ from, to, enter: ({ node }) => {
			if (node.from >= to || node.to <= from) return;
			const parts = heldParts(state, node);
			// Text put in a name's place is its new name. An `<address>` is its own name, so there is none left to type into.
			if (parts.length && ((!insert.length && !composing) || parts[0].bare || from <= node.from)) reached.push(node);
		} });
	});
	// An edit no address is in the way of is kept as it came.
	const apply = (goes: SyntaxNode[]) => edits.flatMap((edit): Edit[] => {
		const { from, to, insert } = edit, taken = from < to ? withoutHeld(state, from, to, goes) : [{ from, to }];
		if (taken.length === 1 && taken[0].from === from && taken[0].to === to) return [edit];
		const at = taken[0]?.from ?? around(state, from)?.to ?? heldAt(state, from, (part) => part.from === from)?.to ?? from;
		return insert?.length ? [{ from: at, to: at, insert }, ...taken] : taken;
	});
	let changes = apply([]), set = state.changes(changes);
	if (reached.length) {
		const goes = leftUnseen(state, state.update({ changes: set, filter: false }).state, set, reached);
		if (goes.length) { changes = apply(goes); set = state.changes(changes); }
	}
	if (changes.length === edits.length && changes.every((change, n) => change === edits[n])) return tr;
	const first = changes[0];
	const head = first ? set.mapPos(first.from, first.insert ? 1 : -1) : main.head;
	const event = tr.annotation(Transaction.userEvent);
	return { changes: set, selection: { anchor: head }, effects: tr.effects, scrollIntoView: tr.scrollIntoView, ...(event ? { userEvent: event } : {}) };
});

/**
 * A delete key beside a link's hidden parts acts on the text drawn on its own side of them: after the link, Backspace takes from
 * the name. Whichever command the key is bound to, by letter, word or line, is run from there, and if it takes nothing the caret
 * goes back to where the reader had it.
 */
const deleteKeyBesideAddress = Prec.highest(EditorView.domEventHandlers({
	keydown(event, view) {
		const { doc, selection, readOnly } = view.state, { empty, head } = selection.main;
		if (!empty || readOnly) return false;
		const to = event.key === 'Backspace' ? drawnFrom(view.state, head, -1) : event.key === 'Delete' ? drawnFrom(view.state, head, 1) : head;
		if (to === head) return false;
		view.dispatch({ selection: { anchor: to }, filter: false });
		const handled = runScopeHandlers(view, event, 'editor');
		if (view.state.doc.eq(doc) && view.state.selection.main.head === to) view.dispatch({ selection, filter: false });
		return handled;
	},
}));

export const caretBesideAddress: Extension = [caretOutsideAddress, addressKeptWhole, deleteKeyBesideAddress];
