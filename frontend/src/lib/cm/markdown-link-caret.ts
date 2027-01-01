import { syntaxTree } from '@codemirror/language';
import { EditorSelection, EditorState, Transaction, type Extension, type SelectionRange } from '@codemirror/state';
import { EditorView } from '@codemirror/view';
import type { SyntaxNode } from '@lezer/common';
import { showAutolinkMarks } from './markdown-link';
import { cellWrite } from './widget-cell-state';

/**
 * A link's address is hidden, so every place in it is one spot on screen. This keeps the caret, a pressed selection and a
 * delete from stopping part-way through it, where typed words vanish and a delete breaks the link unseen.
 */

/** A stretch of a link's markdown that is not drawn. `bare` is a `<address>`, whose drawn text is the address itself. */
type Hidden = { from: number; to: number; link: SyntaxNode; bare: boolean };

/** What a link or picture hides after its name: to the end of its markdown, in two parts around a title, which is drawn. */
function hiddenParts(state: EditorState, link: SyntaxNode): Hidden[] {
	const marks = link.getChildren('LinkMark'), part = (from: number, to: number, bare = false): Hidden => ({ from, to, link, bare });
	if (link.name === 'Autolink') return marks.length < 2 || state.facet(showAutolinkMarks) ? [] : [part(marks[1].from, link.to, true)];
	if (link.name !== 'Link' && link.name !== 'Image') return [];
	const open = marks.findIndex((mark) => state.sliceDoc(mark.from, mark.to) === '(');
	if (open < 1) return [];
	const name = marks[open - 1].from, title = link.getChild('LinkTitle');
	return title ? [part(name, title.from + 1), part(title.to - 1, link.to)] : [part(name, link.to)];
}

/** The hidden stretch beside or around `at` that `test` picks. */
function hiddenAt(state: EditorState, at: number, test: (part: Hidden) => boolean): Hidden | undefined {
	for (const side of [-1, 1] as const) {
		for (let node: SyntaxNode | null = syntaxTree(state).resolveInner(at, side); node; node = node.parent) {
			const part = hiddenParts(state, node).find(test);
			if (part) return part;
		}
	}
	return undefined;
}

const startingAt = (state: EditorState, at: number) => hiddenAt(state, at, (part) => part.from === at);
const endingAt = (state: EditorState, at: number) => hiddenAt(state, at, (part) => part.to === at);
const around = (state: EditorState, at: number) => hiddenAt(state, at, (part) => part.from < at && at < part.to);

/** Where a press leaves the selection: after the link for a caret, and for a drag, on the drawn side of each address it touches. */
function pressed(state: EditorState, range: SelectionRange): SelectionRange {
	const { from, to, anchor, head, goalColumn } = range;
	const start = around(state, from) ?? startingAt(state, from), first = start?.to ?? from;
	if (range.empty) return start ? EditorSelection.cursor(first, 0, undefined, goalColumn) : range;
	const end = around(state, to) ?? endingAt(state, to) ?? startingAt(state, to);
	const last = !end ? to : from <= end.link.from ? end.to : Math.min(to, end.from);
	if (first >= last) return EditorSelection.cursor(first, 0, undefined, goalColumn);
	return anchor < head ? EditorSelection.range(first, last, goalColumn) : EditorSelection.range(last, first, goalColumn);
}

/** Where a key, or a caret the editor sets, comes to rest: past a hidden stretch, on the side it was heading for. */
function stepped(state: EditorState, next: SelectionRange): SelectionRange {
	// Beside `<address>` there is no name to add to: words typed before its hidden `>` would go into the address.
	const bare = next.empty ? startingAt(state, next.head) : undefined;
	const hidden = around(state, next.head) ?? (bare?.bare ? bare : undefined), was = state.selection.main.head;
	if (!hidden) return next;
	const back = was > next.head && was <= hidden.to, head = !back ? hidden.to : hidden.bare ? hidden.from - 1 : hidden.from;
	return next.empty ? EditorSelection.cursor(head, 0, undefined, next.goalColumn) : EditorSelection.range(next.anchor, head, next.goalColumn);
}

/**
 * The caret is moved as it arrives, not the text as it is typed: a phone keyboard composes a word in place, and moving the
 * text under it writes the word twice. An edit's own caret is left alone, so an address being typed by hand is not interrupted.
 */
const caretOutsideAddress = EditorState.transactionFilter.of((tr) => {
	if (!tr.selection || tr.docChanged || tr.selection.ranges.length > 1) return tr;
	const next = tr.selection.main, byPress = tr.isUserEvent('select.pointer');
	if (!next.empty && !tr.isUserEvent('select')) return tr;
	const selection = (byPress ? pressed : stepped)(tr.startState, next);
	return selection.eq(next) ? tr : [tr, { selection: EditorSelection.create([selection]) }];
});

/** The parts of a range a reader's delete takes: all of a link whose drawn text it covers, and nothing of an address otherwise. */
function withoutAddresses(state: EditorState, from: number, to: number): Array<{ from: number; to: number }> {
	const kept: Hidden[] = [];
	let end = to;
	syntaxTree(state).iterate({
		from, to,
		enter: ({ node }) => {
			const parts = hiddenParts(state, node);
			if (!parts.length) return;
			if (from <= node.from && to >= parts[parts.length - 1].from) end = Math.max(end, node.to);
			else kept.push(...parts);
		},
	});
	const taken: Array<{ from: number; to: number }> = [];
	let at = from;
	for (const part of kept.sort((a, b) => a.from - b.from)) {
		if (part.from > at) taken.push({ from: at, to: Math.min(part.from, end) });
		at = Math.max(at, part.to);
	}
	if (at < end) taken.push({ from: at, to: end });
	return taken;
}

/** A delete, or typing over a selection, never takes part of an address: it takes the whole link or leaves the address as it is. */
const addressKeptWhole = EditorState.transactionFilter.of((tr) => {
	const state = tr.startState, { main } = state.selection;
	// A cell's editor has already kept its addresses whole by the time its text is written to the document.
	if (!tr.docChanged || !(tr.isUserEvent('delete') || tr.isUserEvent('input')) || tr.annotation(cellWrite)) return tr;
	// An address being typed by hand can be corrected by hand.
	if (main.empty && around(state, main.head)) return tr;
	const changes: Array<{ from: number; to: number; insert?: typeof tr.newDoc }> = [];
	let changed = false;
	tr.changes.iterChanges((from, to, _newFrom, _newTo, insert) => {
		const taken = from < to ? withoutAddresses(state, from, to) : [{ from, to }];
		if (taken.length === 1 && taken[0].from === from && taken[0].to === to) { changes.push({ from, to, insert }); return; }
		changed = true;
		const at = taken[0]?.from ?? around(state, from)?.to ?? startingAt(state, from)?.to ?? from;
		if (insert.length) changes.push({ from: at, to: at, insert });
		changes.push(...taken);
	});
	if (!changed) return tr;
	const set = state.changes(changes), first = changes[0];
	const head = first ? set.mapPos(first.from, first.insert ? 1 : -1) : main.head;
	const event = tr.annotation(Transaction.userEvent);
	return { changes: set, selection: { anchor: head }, effects: tr.effects, scrollIntoView: tr.scrollIntoView, ...(event ? { userEvent: event } : {}) };
});

/** A delete key beside an address acts on the text drawn on its own side of it: Backspace on the link's name, Delete on what follows the link. */
const deleteKeyBesideAddress = EditorView.domEventObservers({
	keydown(event, view) {
		const { empty, head } = view.state.selection.main;
		if (!empty || view.state.readOnly) return;
		const to = event.key === 'Backspace' ? endingAt(view.state, head)?.from : event.key === 'Delete' ? startingAt(view.state, head)?.to : undefined;
		// The key goes on to whichever command it is bound to, by letter, word or line, which now starts from drawn text.
		if (to !== undefined) view.dispatch({ selection: { anchor: to }, filter: false });
	},
});

export const caretBesideAddress: Extension = [caretOutsideAddress, addressKeptWhole, deleteKeyBesideAddress];
