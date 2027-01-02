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

/** Whether nothing of a link is left on screen, its name or its title, once what is drawn from `from` to `to` is gone. A space alone is nothing to see. */
function nothingDrawn(state: EditorState, link: SyntaxNode, from = -1, to = -1): boolean {
	const gone = [{ from, to }];
	let picture = false;
	link.cursor().iterate((node) => {
		if (node.name === 'Image' && renderableImage(state, node.node)) {
			picture ||= from > node.from || to < node.to;
			gone.push({ from: node.from, to: node.to });
			return false;
		}
		const syntax = hiddenSyntax(state, node);
		if (syntax) gone.push(syntax);
		gone.push(...heldParts(state, node.node));
	});
	let at = link.from, left = '';
	for (const part of gone.sort((a, b) => a.from - b.from)) {
		if (part.from > at) left += state.sliceDoc(at, Math.min(part.from, link.to));
		at = Math.max(at, part.to);
	}
	return !picture && !(left + state.sliceDoc(Math.min(at, link.to), link.to)).trim();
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
		if (part.opens === dir < 0 && nothingDrawn(state, part.link)) break;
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

/**
 * The parts of a range a reader's edit takes: all of a link it leaves nothing of on screen, and nothing of its address or marks
 * otherwise. With `renames`, text takes the range's place, so a link whose name alone is covered stays, for its new name.
 */
function withoutHeld(state: EditorState, from: number, to: number, renames: boolean): Array<{ from: number; to: number }> {
	let kept: Held[] = [], start = from, end = to;
	syntaxTree(state).iterate({
		from, to,
		enter: () => undefined,
		// On the way out, so a picture taken from inside a link counts towards the link around it.
		leave: ({ node }) => {
			const parts = heldParts(state, node);
			if (!parts.length) return;
			// An `<address>` is its own name, so with all of it gone there is no name left to type a new one into.
			const reached = start < node.to && end > node.from && (!renames || parts[0].bare || start <= node.from);
			if (!reached || !nothingDrawn(state, node, start, end)) { kept.push(...parts); return; }
			start = Math.min(start, node.from);
			end = Math.max(end, node.to);
			// An address inside this link, such as that of a picture with no description, goes with it.
			kept = kept.filter((part) => part.to <= node.from || part.from >= node.to);
		},
	});
	const taken: Array<{ from: number; to: number }> = [];
	let at = start;
	for (const part of kept.sort((a, b) => a.from - b.from)) {
		if (Math.min(part.from, end) > at) taken.push({ from: at, to: Math.min(part.from, end) });
		at = Math.max(at, Math.min(part.to, end));
	}
	if (at < end) taken.push({ from: at, to: end });
	return taken;
}

/**
 * The links a delete reached and left with nothing drawn, as they stand after it. Taking letters can change what the marks around
 * them mean, so this reads the text the delete leaves. Text that was no link before, such as code, is not taken for becoming one.
 */
function leftUnseen(before: EditorState, after: EditorState, set: ChangeSet): Array<{ from: number; to: number }> {
	const unseen: Array<{ from: number; to: number }> = [];
	set.iterChangedRanges((from, to) => syntaxTree(before).iterate({
		from, to,
		enter: ({ node }) => {
			if (node.from >= to || node.to <= from || !heldParts(before, node).length) return;
			const at = set.mapPos(node.from, 1), link = heldAt(after, at, (part) => part.opens && part.from === at)?.link;
			if (!link || !nothingDrawn(after, link)) return;
			if (!unseen.some((other) => other.from === link.from)) unseen.push({ from: link.from, to: link.to });
			return false;
		},
	}));
	return unseen;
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
	const changes: Array<{ from: number; to: number; insert?: typeof tr.newDoc }> = [];
	let changed = false;
	tr.changes.iterChanges((from, to, _newFrom, _newTo, insert) => {
		const taken = from < to ? withoutHeld(state, from, to, insert.length > 0 || tr.isUserEvent('input.type.compose')) : [{ from, to }];
		if (taken.length === 1 && taken[0].from === from && taken[0].to === to) { changes.push({ from, to, insert }); return; }
		changed = true;
		const at = taken[0]?.from ?? around(state, from)?.to ?? heldAt(state, from, (part) => part.from === from)?.to ?? from;
		if (insert.length) changes.push({ from: at, to: at, insert });
		changes.push(...taken);
	});
	let set = changed ? state.changes(changes) : tr.changes;
	if (changes.every(({ insert }) => !insert?.length) && !tr.isUserEvent('input.type.compose')) {
		const after = changed ? state.update({ changes: set, filter: false }).state : tr.state, unseen = leftUnseen(state, after, set);
		if (unseen.length) { set = set.compose(after.changes(unseen)); changed = true; }
	}
	if (!changed) return tr;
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
