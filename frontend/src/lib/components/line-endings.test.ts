// Requirements 1 to 5, written against what a person sees (line and column), so any direction can be put under them.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { fromStore, writable } from 'svelte/store';
import * as Y from 'yjs';
import { EditorView, runScopeHandlers } from '@codemirror/view';
vi.mock('$lib/api/docs', () => ({ fetchComments: vi.fn(), postComment: vi.fn(), patchComment: vi.fn(), persistPositions: vi.fn() }));
import MarkdownEditor from './MarkdownEditor.svelte';
import { StateEffect } from '@codemirror/state';
import { emailHeader } from '$lib/cm/email-header';
import { historyField, undo as cmUndo } from '@codemirror/commands';
import { acceptSuggestion as accept } from '$lib/cm/suggestionAcceptance';
import { trackOverlaySheet } from '$lib/cm/visible-region';

type Props = Record<string, unknown>;
type Opened = { view: EditorView; host: HTMLElement; stored: () => string; text: Y.Text | null; props: Props; component: object; swap: (next: Y.Text | null) => void };
let close: (() => void)[] = [];
// CodeMirror stops an edit's own parse after a few milliseconds and finishes later, so on a busy machine a file and its
// twin would stop at different places. With the clock held, every edit is parsed to the end.
beforeEach(() => { const now = Date.now(), clock = vi.spyOn(Date, 'now').mockReturnValue(now); return () => clock.mockRestore(); });
afterEach(() => { close.forEach((stop) => stop()); close = []; });

function open(raw: string, live: boolean, extra: Props = {}): Opened {
	Range.prototype.getClientRects ??= () => [] as unknown as DOMRectList;
	Range.prototype.getBoundingClientRect ??= () => new DOMRect();
	const text = live ? new Y.Doc().getText('t') : null;
	text?.insert(0, raw);
	const saved = writable(live ? '' : raw), current = fromStore(saved), store = writable<Y.Text | null>(text), live$ = fromStore(store);
	const host = document.createElement('div'); document.body.appendChild(host);
	const props = Object.defineProperties({}, Object.getOwnPropertyDescriptors({
		get value() { return current.current; }, set value(next: string) { saved.set(next); },
		get liveText() { return live$.current; }, typingAllowed: true, ...extra,
	})) as Props;
	const component = mount(MarkdownEditor, { target: host, props: props as never });
	flushSync();
	close.push(() => { unmount(component); host.remove(); });
	return {
		view: EditorView.findFromDOM(host.querySelector<HTMLElement>('.cm-editor')!)!, host,
		stored: () => text ? text.toString() : current.current,
		text, props, component: component as unknown as object,
		// Another live text under the same open editor, as a reset or a replacement gives.
		swap: (next: Y.Text | null) => { store.set(next); flushSync(); },
	};
}
/** A lone `\r`, left when someone else cuts an ending in two, is a line break too, as it is today. */
const shownAs = (text: string) => text.replace(/\r\n?/g, '\n');
const seen = (view: EditorView) => view.state.doc.toString().replace(/\r\n/g, '\n');
/** A visible place: line from 1, column from 0; column -1 is the visible end of the line. */
function at(view: EditorView, line: number, column: number) {
	const found = view.state.doc.line(line);
	return found.from + (column < 0 ? found.text.replace(/\r$/, '').length : column);
}
const caret = (view: EditorView, line: number, column: number, toLine = line, toColumn = column) => { view.dispatch({ selection: { anchor: at(view, line, column), head: at(view, toLine, toColumn) } }); flushSync(); };
const type = (view: EditorView, text: string) => { view.dispatch(view.state.replaceSelection(text), { userEvent: 'input.type' }); flushSync(); };
const press = (view: EditorView, key: string, mods: KeyboardEventInit = {}) => { const ran = runScopeHandlers(view, new KeyboardEvent('keydown', { key, ...mods }), 'editor'); flushSync(); return ran; };
const undo = (view: EditorView) => press(view, 'z', { ctrlKey: true });
const redo = (view: EditorView) => press(view, 'y', { ctrlKey: true });
const paste = (view: EditorView, text: string) => {
	const event = new Event('paste', { bubbles: true, cancelable: true });
	Object.defineProperty(event, 'clipboardData', { value: { getData: (kind: string) => kind === 'text/plain' ? text : '', files: [] } });
	view.contentDOM.dispatchEvent(event); flushSync();
};

const CRLF = 'one\r\ntwo\r\nthree\r\nfour\r\n';
/** Lines 1 and 3 end in CRLF, 2 and 4 in LF. */
const MIXED = 'one\r\ntwo\nthree\r\nfour\n';
const LF = 'one\ntwo\nthree\nfour\n';

type Edit = [name: string, run: (view: EditorView) => void, crlf: string, mixed: string];
const EDITS: Edit[] = [
	['type at a line start', (v) => { caret(v, 3, 0); type(v, 'X'); }, 'one\r\ntwo\r\nXthree\r\nfour\r\n', 'one\r\ntwo\nXthree\r\nfour\n'],
	['type at a line end', (v) => { caret(v, 3, -1); type(v, 'X'); }, 'one\r\ntwo\r\nthreeX\r\nfour\r\n', 'one\r\ntwo\nthreeX\r\nfour\n'],
	['Backspace at a line start', (v) => { caret(v, 4, 0); press(v, 'Backspace'); }, 'one\r\ntwo\r\nthreefour\r\n', 'one\r\ntwo\nthreefour\n'],
	['Backspace at a line end', (v) => { caret(v, 3, -1); press(v, 'Backspace'); }, 'one\r\ntwo\r\nthre\r\nfour\r\n', 'one\r\ntwo\nthre\r\nfour\n'],
	['Delete at a line end', (v) => { caret(v, 3, -1); press(v, 'Delete'); }, 'one\r\ntwo\r\nthreefour\r\n', 'one\r\ntwo\nthreefour\n'],
	['Delete at a line start', (v) => { caret(v, 3, 0); press(v, 'Delete'); }, 'one\r\ntwo\r\nhree\r\nfour\r\n', 'one\r\ntwo\nhree\r\nfour\n'],
	['delete a selection across lines', (v) => { caret(v, 1, 2, 3, 2); press(v, 'Backspace'); }, 'onree\r\nfour\r\n', 'onree\r\nfour\n'],
	['delete a selection that starts at a line end', (v) => { caret(v, 1, -1, 3, 0); press(v, 'Delete'); }, 'onethree\r\nfour\r\n', 'onethree\r\nfour\n'],
	['Enter inside a line', (v) => { caret(v, 3, 2); press(v, 'Enter'); }, 'one\r\ntwo\r\nth\r\nree\r\nfour\r\n', 'one\r\ntwo\nth\r\nree\r\nfour\n'],
	['Enter at a line end', (v) => { caret(v, 3, -1); press(v, 'Enter'); type(v, 'new'); }, 'one\r\ntwo\r\nthree\r\nnew\r\nfour\r\n', 'one\r\ntwo\nthree\r\nnew\r\nfour\n'],
	['End, then type', (v) => { caret(v, 3, 1); press(v, 'End'); type(v, 'X'); }, 'one\r\ntwo\r\nthreeX\r\nfour\r\n', 'one\r\ntwo\nthreeX\r\nfour\n'],
	['paste two lines copied from Windows', (v) => { caret(v, 3, 0); paste(v, 'a\r\nb'); }, 'one\r\ntwo\r\na\r\nbthree\r\nfour\r\n', 'one\r\ntwo\na\r\nbthree\r\nfour\n'],
	['move a line down', (v) => { caret(v, 1, 0); press(v, 'ArrowDown', { altKey: true }); }, 'two\r\none\r\nthree\r\nfour\r\n', ''],
	['select everything and delete', (v) => { press(v, 'a', { ctrlKey: true }); press(v, 'Backspace'); }, '', ''],
];

const FILES: [string, string, 2 | 3][] = [['CRLF', CRLF, 2], ['mixed', MIXED, 3]];
describe.each([['live', true], ['plain', false]] as [string, boolean][])('%s', (_kind, live) => {
	describe.each(FILES)('%s file', (_name, raw, wanted) => {
		it('R1 opening changes nothing', () => {
			const { stored, view } = open(raw, live);
			expect(stored()).toBe(raw);
			expect(seen(view)).toBe(LF);
		});
		it.each(EDITS)('R2/R3 %s, then undo and redo', (...edit) => {
			const { stored, view } = open(raw, live), expected = edit[wanted] as string;
			edit[1](view);
			const after = stored();
			if (expected || edit[0].startsWith('select')) expect(after).toBe(expected);
			expect(seen(view)).toBe(after.replace(/\r\n/g, '\n'));
			for (let n = 0; n < 4 && stored() !== raw; n++) undo(view);
			expect(stored()).toBe(raw);
			expect(seen(view)).toBe(LF);
			for (let n = 0; n < 4 && stored() !== after; n++) redo(view);
			expect(stored()).toBe(after);
			expect(seen(view)).toBe(after.replace(/\r\n/g, '\n'));
		});
	});
	it.each(EDITS)('R4 LF file: %s', (_name, run, crlf) => {
		const { stored, view } = open(LF, live);
		run(view);
		expect(stored()).toBe(crlf.replace(/\r\n/g, '\n'));
		expect(view.state.doc.toString()).not.toContain('\r');
	});
	it('R1 the arrow keys never stop inside a line ending', () => {
		const { view } = open(CRLF, live);
		caret(view, 1, 2);
		const places: string[] = [];
		for (let n = 0; n < 3; n++) { press(view, 'ArrowRight'); const { head } = view.state.selection.main, line = view.state.doc.lineAt(head); places.push(`${line.number}:${head - line.from}`); }
		expect(places).toEqual(['1:3', '2:0', '2:1']);
	});
});

describe.each(FILES)('live %s file, comments', (_name, raw) => {
	it('R2 a stored comment on a late line is drawn on its words', () => {
		const from = raw.indexOf('four');
		const { view } = open(raw, true, { highlights: [{ from, to: from + 4, id: 'c1' }] });
		expect([...view.dom.querySelectorAll('.cm-comment-anchor')].map((el) => el.textContent).join('')).toBe('four');
	});
	it('R2 selected words on a late line are offered at their stored place', () => {
		const offers: { from: number; to: number; text: string }[] = [];
		const { view, text } = open(raw, true, { onSelect: (offer: never) => { if (offer) offers.push(offer); } });
		view.coordsAtPos = () => ({ left: 0, right: 0, top: 0, bottom: 0 });
		caret(view, 4, 0, 4, 4);
		const offer = offers.at(-1)!;
		expect(text!.toString().slice(offer.from, offer.to)).toBe('four');
	});
	it('R2 an edit above is reported in stored positions', () => {
		const from = raw.indexOf('four'), moved: number[] = [];
		const { view, text } = open(raw, true, { onEdit: (changes: { mapPos(pos: number): number }) => { moved.push(changes.mapPos(from)); } });
		caret(view, 3, 0); type(view, 'XY');
		expect(moved).toEqual([text!.toString().indexOf('four')]);
	});
	it('R5 a collaborator’s edits land where they were made, and typing after them too', () => {
		const { view, text } = open(raw, true);
		const peer = new Y.Doc(); Y.applyUpdate(peer, Y.encodeStateAsUpdate(text!.doc!));
		text!.doc!.on('update', (update: Uint8Array, origin: unknown) => { if (origin !== 'peer') Y.applyUpdate(peer, update, 'editor'); });
		peer.on('update', (update: Uint8Array, origin: unknown) => { if (origin !== 'editor') Y.applyUpdate(text!.doc!, update, 'peer'); });
		const theirs = peer.getText('t'), check = () => { flushSync(); expect(text!.toString()).toBe(theirs.toString()); expect(shownAs(view.state.doc.toString())).toBe(shownAs(theirs.toString())); };
		caret(view, 4, 2);
		theirs.insert(theirs.toString().indexOf('two'), 'new\r\nlines\r\n'); check();
		type(view, 'X'); check();
		expect(theirs.toString()).toContain('foXur');
		theirs.delete(theirs.toString().indexOf('three') - 1, 3); check();
		theirs.insert(theirs.toString().indexOf('lines') + 5, '!'); check();
		undo(view); check();
		expect(theirs.toString()).toContain('four');
		expect(theirs.toString()).toContain('lines!');
	});
	it('R5 a collaborator who changes only a line ending changes nothing seen', () => {
		const { view, text } = open(raw, true);
		text!.delete(3, 1); flushSync();
		expect(text!.toString()).toBe(raw.replace('one\r\n', 'one\n'));
		expect(seen(view)).toBe(LF);
		caret(view, 4, 0); type(view, 'X');
		expect(text!.toString()).toBe(raw.replace('one\r\n', 'one\n').replace('four', 'Xfour'));
	});
});

/** What each markdown form draws, line endings aside. A form drawn differently in a CRLF file is a reader of the text that the hidden `\r` reaches. */
const FORMS: Record<string, string> = {
	headings: '# One\n\nTwo\n===\n\n## Three ##\n\ntext\n',
	lists: '- a\n- b\n  - c\n\n1. x\n2. y\n\ntext\n',
	tasks: '- [ ] a\n- [x] b\n\ntext\n',
	table: 'before\n\n| A | B |\n| --- | --- |\n| 1 | 2 |\n| 3 | 4 |\n\nafter\n',
	'table without outer pipes': 'A | B\n--- | ---\n1 | 2\n\nafter\n',
	'fenced code': 'text\n\n```js\nconst a = 1;\n\nlet b;\n```\n\nafter\n',
	mermaid: 'text\n\n```mermaid\ngraph TD\nA-->B\n```\n\nafter\n',
	quote: '> a\n> b\n\n---\n\nafter\n',
	links: 'See [this](https://a.example)\nand https://b.example\n\n**bold**\n*it*\n`code`\n',
	image: 'text\n\n![alt](a.png)\n\nafter\n',
};
const drawn = (view: EditorView) => { const copy = view.contentDOM.cloneNode(true) as HTMLElement; copy.querySelectorAll('.cm-widgetBuffer').forEach((el) => el.remove()); copy.querySelectorAll('span:empty').forEach((el) => { if (!el.className) el.remove(); }); return copy.innerHTML.replace(/\r/g, '').replace(/<br>/g, '').replace(/ data-(paint-signature|src-length|widget-[a-z-]*)="[^"]*"/g, ''); };
describe('R2 a CRLF document draws as its LF twin', () => {
	it.each(Object.entries(FORMS))('%s', (_name, form) => {
		const lf = open(form, true, { imageBase: { path: 'a/b.md', projectId: null } }), crlf = open(form.replace(/\n/g, '\r\n'), true, { imageBase: { path: 'a/b.md', projectId: null } });
		for (const { view } of [lf, crlf]) caret(view, view.state.doc.lines, 0);
		expect(drawn(crlf.view)).toBe(drawn(lf.view));
	});
});

const clickCell = (view: EditorView, row: number, col: number) => { view.dom.querySelector('table')!.rows[row].cells[col].dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true })); flushSync(); };
const cell = (view: EditorView) => EditorView.findFromDOM(view.dom.querySelector<HTMLElement>('.cm-md-cell-editor .cm-editor')!)!;
const typeCell = (view: EditorView, text: string) => { const inner = cell(view), end = inner.state.doc.length; inner.dispatch({ changes: { from: end, insert: text }, selection: { anchor: end + text.length }, userEvent: 'input.type' }); flushSync(); };
const pressCell = (view: EditorView, key: string) => { cell(view).contentDOM.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true })); flushSync(); };
const TABLE = 'x\n\n| A | B |\n| --- | --- |\n| 1 | 2 |\n| 3 | 4 |\nnext\n';
const OPEN_TABLE = 'A | B\n--- | ---\n1 | 2\n3\n\nafter\n';
const EMAIL = 'From: a@example.com\nTo: b@example.com\nSubject: Hi\n\nHello\n-- \nAlex\n';
const asEmail = (view: EditorView) => { view.dispatch({ effects: StateEffect.appendConfig.of(emailHeader({ quiet: [], answered: null, header: null, rereads: true, attachmentsKey: '', mountAttachments: null })) }); flushSync(); };
const TWINS: [string, string, (view: EditorView) => void][] = [
	['Enter continues a list', '- a\n- b\n\nz\n', (v) => { caret(v, 2, -1); press(v, 'Enter'); type(v, 'c'); }],
	['Enter on an empty list item ends the list', '- a\n- \n\nz\n', (v) => { caret(v, 2, -1); press(v, 'Enter'); type(v, 'c'); }],
	['Enter inside a numbered list', '1. a\n2. bc\n3. d\n', (v) => { caret(v, 2, 4); press(v, 'Enter'); }],
	['Backspace after a list marker', '- a\n- \n', (v) => { caret(v, 2, 2); press(v, 'Backspace'); }],
	['Tab indents the chosen lines', LF, (v) => { caret(v, 2, 0, 3, 2); press(v, 'Tab'); }],
	['Ctrl+Enter opens a line below', LF, (v) => { caret(v, 2, 1); press(v, 'Enter', { ctrlKey: true }); type(v, 'N'); }],
	['delete a whole line', LF, (v) => { caret(v, 2, 1); press(v, 'k', { ctrlKey: true, shiftKey: true }); }],
	['copy a line down', LF, (v) => { caret(v, 2, 1); press(v, 'ArrowDown', { altKey: true, shiftKey: true }); }],
	['move the last line up', 'one\ntwo\nthree', (v) => { caret(v, 3, 1); press(v, 'ArrowUp', { altKey: true }); }],
	['Ctrl+Delete at a line end', LF, (v) => { caret(v, 2, -1); press(v, 'Delete', { ctrlKey: true }); }],
	['Ctrl+Backspace at a line start', LF, (v) => { caret(v, 3, 0); press(v, 'Backspace', { ctrlKey: true }); }],
	['Shift+End then type over it', LF, (v) => { caret(v, 2, 1); press(v, 'End', { shiftKey: true }); type(v, 'X'); }],
	['Ctrl+Right at a line end', LF, (v) => { caret(v, 2, -1); press(v, 'ArrowRight', { ctrlKey: true }); }],
	['Ctrl+Right twice across a line end', LF, (v) => { caret(v, 2, 0); press(v, 'ArrowRight', { ctrlKey: true }); press(v, 'ArrowRight', { ctrlKey: true }); }],
	['Ctrl+Left at a line start', LF, (v) => { caret(v, 3, 0); press(v, 'ArrowLeft', { ctrlKey: true }); }],
	['Shift+Right over a line end, then Delete', LF, (v) => { caret(v, 2, -1); press(v, 'ArrowRight', { shiftKey: true }); press(v, 'Delete'); }],
	['Shift+Left over a line end, then Backspace', LF, (v) => { caret(v, 3, 0); press(v, 'ArrowLeft', { shiftKey: true }); press(v, 'Backspace'); }],
	['Right twice over an empty line', 'a\n\nb\n', (v) => { caret(v, 1, -1); press(v, 'ArrowRight'); press(v, 'ArrowRight'); type(v, 'X'); }],
	['Delete an empty line from the line above', 'a\n\nb\n', (v) => { caret(v, 1, -1); press(v, 'Delete'); }],
	['Enter on an empty line', 'a\n\nb\n', (v) => { caret(v, 2, 0); press(v, 'Enter'); }],
	['Enter over a selection from an empty line to an empty line', 'a\n\nb\n\nc', (v) => { caret(v, 2, 0, 4, 0); press(v, 'Enter'); }],
	['Delete twice at a line end', LF, (v) => { caret(v, 1, -1); press(v, 'Delete'); press(v, 'Delete'); }],
	['type in a table cell, Tab, type', TABLE, (v) => { clickCell(v, 1, 0); typeCell(v, 'x'); pressCell(v, 'Tab'); typeCell(v, 'y'); }],
	['type in a cell of a table without outer pipes', OPEN_TABLE, (v) => { clickCell(v, 1, 1); typeCell(v, 'x'); }],
	['type in a cell its row does not have yet', OPEN_TABLE, (v) => { clickCell(v, 2, 1); typeCell(v, 'x'); }],
	['Tab out of a table and type below it', TABLE, (v) => { clickCell(v, 2, 1); pressCell(v, 'Tab'); type(v, 'below'); }],
	['type under a table that ends the document', '| A | B |\n| --- | --- |\n| 1 | 2 |\n', (v) => { caret(v, 4, 0); type(v, 'below'); }],
	['open an email draft', EMAIL, (v) => { asEmail(v); }],
	['add Cc to an email draft', EMAIL, (v) => { asEmail(v); v.dom.querySelector<HTMLElement>('.cm-email-cc-add')?.click(); flushSync(); type(v, 'c@example.com'); }],
	['type at the start of an email draft', EMAIL, (v) => { asEmail(v); caret(v, 1, 0); type(v, 'X'); }],
	['select an email draft and delete it', EMAIL, (v) => { asEmail(v); press(v, 'a', { ctrlKey: true }); press(v, 'Backspace'); }],
];
const place = (view: EditorView) => { const { head } = view.state.selection.main, line = view.state.doc.lineAt(head); return `${line.number}:${head - line.from}`; };
describe('R2 the same keys do the same in a CRLF file as in its LF twin', () => {
	it.each(TWINS)('%s', (_name, form, run) => {
		const lf = open(form, true), crlf = open(form.replace(/\n/g, '\r\n'), true);
		run(lf.view);
		run(crlf.view);
		expect(crlf.stored()).toBe(lf.stored().replace(/\n/g, '\r\n'));
		expect(place(crlf.view)).toBe(place(lf.view));
		expect(drawn(crlf.view)).toBe(drawn(lf.view));
	});
});

/** What a phone or an input method does: the browser changes the page itself and CodeMirror reads the result back. */
describe.each(FILES)('native input in a live %s file', (_name, raw, wanted) => {
	const lineEl = (view: EditorView, line: number) => view.contentDOM.querySelectorAll<HTMLElement>('.cm-line')[line - 1];
	const flush = (view: EditorView) => { document.dispatchEvent(new Event('selectionchange')); (view as unknown as { observer: { flush(): void } }).observer.flush(); flushSync(); };
	it('R2 a tap at the end of a line leaves the caret there', () => {
		const { view } = open(raw, true), el = lineEl(view, 3);
		view.contentDOM.focus();
		Object.assign((view as unknown as { inputState: object }).inputState, { lastSelectionOrigin: 'select.pointer', lastSelectionTime: Date.now() });
		document.getSelection()!.collapse(el, el.childNodes.length);
		flush(view);
		expect(place(view)).toBe('3:5');
	});
	it('R2 a click past the end of a line leaves the caret there', () => {
		const { view, stored } = open(raw, true), line = view.state.doc.line(3);
		(view as unknown as { posAndSideAtCoords: unknown }).posAndSideAtCoords = () => ({ pos: line.to, assoc: -1 });
		view.contentDOM.dispatchEvent(new MouseEvent('mousedown', { button: 0, detail: 1, bubbles: true, cancelable: true })); flushSync();
		document.dispatchEvent(new MouseEvent('mouseup', { button: 0, bubbles: true })); flushSync();
		type(view, 'X');
		expect(stored()).toBe(EDITS[1][wanted]);
	});
	it('R2 text the browser puts at the end of a line is stored there', async () => {
		const { view, stored } = open(raw, true), el = lineEl(view, 3);
		view.contentDOM.focus(); caret(view, 3, -1);
		const added = document.createTextNode('X'); el.appendChild(added);
		document.getSelection()!.collapse(added, 1);
		await Promise.resolve(); flush(view);
		expect(stored()).toBe(EDITS[1][wanted]);
	});
	it('R2 text the browser puts in an empty line is stored there', async () => {
		const { view, stored } = open(raw.replace('three', ''), true), el = lineEl(view, 3);
		view.contentDOM.focus(); caret(view, 3, 0);
		const added = document.createTextNode('X'); el.insertBefore(added, el.firstChild);
		document.getSelection()!.collapse(added, 1);
		await Promise.resolve(); flush(view);
		expect(stored()).toBe(raw.replace('three', 'X'));
	});
});
it('R2 an agent’s streamed edit is previewed at its place on a late line', async () => {
	const { textDigest } = await import('$lib/stores/documentWire');
	for (const raw of [CRLF, MIXED]) {
		let send: (frame: never) => void = () => {};
		const { view } = open(raw, true, { previews: { onFrame: (listener: (frame: never) => void) => { send = listener; return () => {}; } } });
		const from = raw.indexOf('four');
		send({ type: 'doc_preview', call_id: 'c', thread_id: 't', name: 'A', digest: await textDigest(raw), slots: [{ slot: 0, from, to: from + 4, at: 0, text: 'five' }] } as never);
		await new Promise((done) => setTimeout(done, 100)); flushSync();
		const text = view.contentDOM.querySelectorAll<HTMLElement>('.cm-line')[3];
		expect(text.querySelector('.cm-presence-cursor')).not.toBeNull();
		expect(text.querySelector('.cm-presence-select')!.textContent!.startsWith('f')).toBe(true);
	}
});

function random(seed: number) { return () => { seed = (seed * 1103515245 + 12345) & 0x7fffffff; return seed / 0x7fffffff; }; }
type Step = (view: EditorView) => void;
/** One random act of a person, in visible places so that every file takes the same one. */
function step(next: () => number, lines: string[]): Step {
	const pick = (n: number) => Math.floor(next() * n);
	const spot = () => { const line = pick(lines.length); return [line + 1, next() < 0.4 ? (next() < 0.5 ? 0 : lines[line].length) : pick(lines[line].length + 1)] as const; };
	const [a, b, c, d] = [...spot(), ...spot()], keys: [string, KeyboardEventInit][] = [['Backspace', {}], ['Delete', {}], ['Enter', {}], ['Backspace', { ctrlKey: true }], ['Delete', { ctrlKey: true }], ['ArrowUp', { altKey: true }], ['ArrowDown', { altKey: true }], ['ArrowDown', { altKey: true, shiftKey: true }], ['k', { ctrlKey: true, shiftKey: true }], ['Tab', {}], ['ArrowRight', {}], ['ArrowLeft', { shiftKey: true }]];
	const act = pick(4), key = keys[pick(keys.length)], range = next() < 0.35, text = ['x', 'yz ', '\n', 'p\nq', '- '][pick(5)];
	if (process.env.STEPS) console.log('STEP', JSON.stringify({ a, b, c, d, act, key, range, text }));
	return (view) => {
		if (range) caret(view, a, b, c, d); else caret(view, a, b);
		if (act === 0) type(view, text.replace(/\n/g, '')); else if (act === 1) paste(view, text); else press(view, key[0], key[1]);
	};
}
const BODY = 'alpha beta\n\n- one\n- two\n\n\ngamma\ndelta eps\n1. a\n2. b\n\nend';
/** The stored lines, each with its own ending. */
const storedLines = (text: string) => text.split(/(?<=\n)/);
describe.each([['live', true], ['plain', false]] as [string, boolean][])('R2/R3 random edits, %s', (_kind, live) => {
	it.each([1, 2, 3, 4, 5, 6])('seed %i: a CRLF file follows its LF twin', (seed) => {
		const next = random(seed), lf = open(BODY, live), crlf = open(BODY.replace(/\n/g, '\r\n'), live);
		for (let n = 0; n < 60; n++) {
			const was = lf.stored(), run = step(next, was.split('\n'));
			if (!was.includes('\n')) break; // Nothing is left that says which ending the file used.
			run(lf.view); run(crlf.view);
			expect(crlf.stored(), `step ${n} after ${JSON.stringify(was)}`).toBe(lf.stored().replace(/\n/g, '\r\n'));
			expect(shownAs(crlf.view.state.doc.toString())).toBe(lf.stored());
			expect(place(crlf.view), `caret, step ${n} after ${JSON.stringify(was)}`).toBe(place(lf.view));
		}
	});
	it.each([1, 2, 3, 4, 5, 6])('seed %i: a mixed file keeps the bytes of every line not edited, and undo restores them all', (seed) => {
		const next = random(seed), raw = BODY.split('\n').map((line, n, all) => line + (n === all.length - 1 ? '' : n % 3 ? '\r\n' : '\n')).join('');
		const lf = open(BODY, live), mixed = open(raw, live);
		for (let n = 0; n < 40; n++) {
			const shownWas = lf.stored(), was = storedLines(mixed.stored()), run = step(next, shownWas.split('\n'));
			run(lf.view); run(mixed.view);
			const now = mixed.stored(), shown = lf.stored(), why = `step ${n} after ${JSON.stringify(was.join(''))}`;
			expect(now.replace(/\r\n/g, '\n'), why).toBe(shown);
			const lines = storedLines(now), a = storedLines(shownWas), b = storedLines(shown);
			let head = 0; while (head < a.length && head < b.length && a[head] === b[head]) head++;
			let tail = 0; while (tail < a.length - head && tail < b.length - head && a[a.length - 1 - tail] === b[b.length - 1 - tail]) tail++;
			expect(lines.slice(0, Math.max(0, head - 1)), why).toEqual(was.slice(0, Math.max(0, head - 1)));
			if (tail > 1) expect(lines.slice(1 - tail), why).toEqual(was.slice(1 - tail));
		}
		for (let n = 0; n < 200 && mixed.stored() !== raw; n++) undo(mixed.view);
		expect(mixed.stored()).toBe(raw);
	});
});

const spread = (raw: string, next: () => number) => raw.split('\n').map((line, n, all) => line + (n === all.length - 1 ? '' : next() < 0.6 ? '\r\n' : '\n')).join('');
describe('R5 two people in one mixed file', () => {
	it.each([1, 2, 3, 4, 5, 6, 7, 8])('seed %i: random edits by both, and edits that cut a line ending in two, leave both seeing the stored text', (seed) => {
		const next = random(seed * 77), raw = spread(BODY, next), mine = open(raw, true), other = new Y.Doc();
		Y.applyUpdate(other, Y.encodeStateAsUpdate(mine.text!.doc!));
		const theirText = other.getText('t'), theirs = open('', true, { liveText: theirText } as never);
		mine.text!.doc!.on('update', (update: Uint8Array, origin: unknown) => { if (origin !== 'net') Y.applyUpdate(other, update, 'net'); });
		other.on('update', (update: Uint8Array, origin: unknown) => { if (origin !== 'net') Y.applyUpdate(mine.text!.doc!, update, 'net'); });
		for (let n = 0; n < 60; n++) {
			const was = theirText.toString(), who = next(), why = `step ${n} after ${JSON.stringify(was)}`;
			if (who < 0.2) {
				const at = Math.floor(next() * (was.length + 1)), gone = Math.min(was.length - at, Math.floor(next() * 4));
				other.transact(() => { theirText.delete(at, gone); theirText.insert(at, ['', 'q', '\r\n', '\n'][Math.floor(next() * 4)]); });
			} else if (who < 0.3) undo(who < 0.25 ? mine.view : theirs.view);
			else { const view = who < 0.65 ? mine.view : theirs.view; step(next, view.state.doc.toString().split('\n').map((line) => line.replace(/\r$/, '')))(view); }
			flushSync();
			const now = theirText.toString();
			expect(mine.text!.toString(), why).toBe(now);
			expect(shownAs(mine.view.state.doc.toString()), why).toBe(shownAs(now));
			expect(shownAs(theirs.view.state.doc.toString()), why).toBe(shownAs(now));
		}
	}, 20_000);
});
describe('R2 a comment’s stored place through random edits', () => {
	it.each([1, 2, 3, 4, 5, 6])('seed %i', (seed) => {
		const next = random(seed * 31), raw = spread('intro\n\nmiddle\n\nTARGET words\nafter\nend', next);
		let from = raw.indexOf('TARGET');
		const { view, text } = open(raw, true, { onEdit: (changes: { mapPos(pos: number, assoc?: number): number }) => { from = changes.mapPos(from, 1); } });
		for (let n = 0; n < 40; n++) {
			const lines = view.state.doc.toString().replace(/\r/g, '').split('\n'), target = lines.findIndex((line) => line.startsWith('TARGET'));
			caret(view, 1 + Math.floor(next() * target), next() < 0.5 ? 0 : -1);
			const act = Math.floor(next() * 4);
			if (act === 0) type(view, 'x'); else if (act === 1) press(view, 'Enter'); else if (act === 2) paste(view, 'p\nq'); else if (view.state.doc.lineAt(view.state.selection.main.head).number < target - 1) press(view, 'Delete');
			expect(text!.toString().slice(from, from + 6), `step ${n}`).toBe('TARGET');
		}
	});
});
describe('files with a stray `\\r`', () => {
	it.each([['old Mac', 'a\rb\rc'], ['doubled', 'a\r\r\nb\r\r\n'], ['one alone', 'a\r\nb\rc\n']])('%s: opening, typing and undo keep it', (_name, raw) => {
		for (const live of [true, false]) {
			const { view, stored } = open(raw, live);
			expect(stored()).toBe(raw);
			caret(view, view.state.doc.lines, 0); type(view, 'X');
			expect(stored().replace('X', '')).toBe(raw);
			undo(view);
			expect(stored()).toBe(raw);
		}
	});
});
it.each(FILES)('R3 plain %s file: a reload and an accepted suggestion keep the endings, and undo after it does', (_name, raw) => {
	const opened = open(raw, false);
	const reloaded = raw.replace('two', 'TWO\r\nmore');
	(opened.props as { value: string }).value = reloaded; flushSync();
	expect(opened.stored()).toBe(reloaded);
	expect(shownAs(opened.view.state.doc.toString())).toBe(shownAs(reloaded));
	caret(opened.view, 1, 0); type(opened.view, 'X');
	expect(opened.stored()).toBe('X' + reloaded);
	const accepted = 'X' + reloaded.replace(/three\r\nfour/, 'joined');
	expect(accepted).not.toBe('X' + reloaded);
	accept(opened.view, accepted, 'e', ['s']); flushSync();
	expect(opened.stored()).toBe(accepted);
	cmUndo(opened.view); flushSync();
	expect(opened.stored()).toBe('X' + reloaded);
	cmUndo(opened.view); flushSync();
	expect(opened.stored()).toBe(reloaded);
});

/**
 * Item 2: one test each for the crossings that had none. Every one reads the same way: what the reader sees, at the
 * place the file holds it. Where a Windows file has an LF twin, the two answers must be the same.
 */
/** A Windows file with a word to point at on its third line. */
const WINDOWS = 'intro\r\nmiddle\r\nTARGET\r\nafter\r\n';
/** The same file with ordinary line endings: what the reader sees of the Windows one. */
const LF_OF_WINDOWS = WINDOWS.replace(/\r\n/g, '\n');
const fileWith = (word: string, ending: string) => ['intro', 'middle', word, 'after'].join(ending) + ending;
/** The parts of a mounted MarkdownEditor a caller outside the editor reads. */
type EditorApi = {
	offerFor(from: number, to: number): { from: number; to: number; text: string } | null;
	widgetLabel(from: number | undefined, to: number | undefined, quote: string): string | null | undefined;
	coveredBySheet(from: number, opening: boolean): boolean;
};
const api = (opened: Opened) => opened.component as unknown as EditorApi;

describe('a passage handed to the editor by its stored place', () => {
	it('offers the words the reader sees, and gives them back where the file holds them', () => {
		for (const raw of [WINDOWS, fileWith('TARGET', '\n')]) {
			const opened = open(raw, false);
			opened.view.coordsAtPos = () => ({ left: 0, right: 0, top: 0, bottom: 0 });
			const from = raw.indexOf('TARGET');
			const offer = api(opened).offerFor(from, from + 'TARGET'.length);
			expect(offer, JSON.stringify({ raw })).not.toBeNull();
			expect(raw.slice(offer!.from, offer!.to)).toBe('TARGET');
			expect(offer!.text).toBe('TARGET');
		}
	});
});

describe('a comment card asking the editor what a table or a quote says', () => {
	it('is read from the words the reader sees', () => {
		const CODE = 'text\r\n\r\n```js\r\nconst answer = 42;\r\n```\r\n\r\nafter\r\n';
		const read = (opened: Opened) => {
			const raw = opened.stored(), from = raw.indexOf('const answer = 42;');
			return api(opened).widgetLabel(from, from + 'const answer = 42;'.length, 'const answer = 42;');
		};
		const windows = read(open(CODE, false)), twin = read(open(CODE.replace(/\r\n/g, '\n'), false));
		expect(windows).toBe('“const answer = 42;”');
		expect(windows).toBe(twin);
	});
});

describe('the sheet that covers the text asking whether a place needs revealing', () => {
	/** A six-line Windows file, each line drawn 100px down a 700px pane, with a sheet 200px tall over it. */
	const SHEET_FILE = 'ab\r\ncd\r\nef\r\ngh\r\nij\r\nkl\r\n';
	const band = (top: number, bottom: number) => ({ top, bottom, height: bottom - top, left: 0, right: 100, width: 100, x: 0, y: top, toJSON: () => ({}) }) as DOMRect;
	function drawnDownThePane(opened: Opened) {
		const { view } = opened;
		view.scrollDOM.style.overflowY = 'auto';
		view.scrollDOM.getBoundingClientRect = () => band(0, 700);
		vi.spyOn(view, 'coordsAtPos').mockImplementation((pos: number) => {
			const line = view.state.doc.lineAt(Math.min(pos, view.state.doc.length)).number;
			const top = (line - 1) * 100;
			return { left: 0, right: 10, top, bottom: top + 20 };
		});
	}
	/** The sheet comes up over the pane, `height` pixels tall, after the reader's band has been read once. */
	function sheetOver(opened: Opened, height: number) {
		const backdrop = document.body.appendChild(document.createElement('div'));
		backdrop.setAttribute('data-adaptive-drawer', '');
		backdrop.getBoundingClientRect = () => band(0, 700);
		const panel = backdrop.appendChild(document.createElement('div'));
		Object.defineProperty(panel, 'offsetHeight', { get: () => height });
		trackOverlaySheet(opened.host, () => panel);
		close.push(() => backdrop.remove());
	}
	it('answers the same for the held place in a Windows file as for the seen place in its LF twin', () => {
		const windows = open(WINDOWS, false), twin = open(fileWith('TARGET', '\n'), false);
		expect(api(windows).coveredBySheet(windows.stored().indexOf('TARGET'), true))
			.toBe(api(twin).coveredBySheet(twin.stored().indexOf('TARGET'), true));
	});
	/** A fresh editor for each answer: one editor's band is the last answer's, which would hide a wrong place. */
	function coveredWhenTheSheetRises(word: string) {
		const opened = open(SHEET_FILE, false);
		drawnDownThePane(opened);
		expect(api(opened).coveredBySheet(opened.stored().indexOf(word), true)).toBe(true);
		sheetOver(opened, 200);
		return api(opened).coveredBySheet(opened.stored().indexOf(word), false);
	}
	it('says the sheet covers the last line of a Windows file and not the one above it', () => {
		// The sheet rests 200px off the bottom of the 700px pane: the sixth line (500 to 520) is under it, the fifth (400 to 420) is not.
		expect(coveredWhenTheSheetRises('kl')).toBe(true);
		expect(coveredWhenTheSheetRises('ij')).toBe(false);
	});
});

describe('a jump to a place held in the file', () => {
	it('puts the caret on the words the reader sees', () => {
		const from = WINDOWS.indexOf('after');
		const opened = open(WINDOWS, false, { scrollTo: { from, to: from + 'after'.length, focus: true } });
		expect(opened.view.state.selection.main.anchor).toBe(LF_OF_WINDOWS.indexOf('after'));
		expect(opened.view.state.doc.lineAt(opened.view.state.selection.main.head).text).toBe('after');
		expect(opened.stored()).toBe(WINDOWS);
	});
});

describe('another agent’s caret in the file', () => {
	it('is drawn on the words the reader sees', () => {
		const draw = (opened: Opened) => [...opened.view.dom.querySelectorAll('.cm-presence-arrival')].map((el) => el.textContent).join('');
		/** Another agent's caret over a word, held at the place the file holds that word. */
		const over = (raw: string) => { const from = raw.indexOf('middle'), span = { from, to: from + 'middle'.length }; return [{ threadId: 't1', name: 'Ann', color: '#f00000', span, highlightSpan: span, highlightKind: 'comment' }]; };
		const windows = open(WINDOWS, false, { presence: over(WINDOWS) });
		const twin = open(fileWith('middle', '\n'), false, { presence: over(fileWith('middle', '\n')) });
		expect(draw(windows)).toBe('middle');
		expect(draw(windows)).toBe(draw(twin));
		expect(windows.stored()).toBe(WINDOWS);
	});
});

describe('an unposted comment’s own range', () => {
	it('is marked on the words the reader sees', async () => {
		const { selectComment } = await import('$lib/stores/commentSelection');
		const doc = new Y.Doc(), text = doc.getText('t');
		text.insert(0, WINDOWS);
		const from = WINDOWS.indexOf('middle');
		const opened = open(WINDOWS, false, { pendingComment: selectComment({ doc, text } as never, from, from + 'middle'.length) });
		expect([...opened.view.dom.querySelectorAll('.cm-comment-pending')].map((el) => el.textContent).join('')).toBe('middle');
		expect(opened.stored()).toBe(WINDOWS);
	});
});

describe('an edit that moves the text', () => {
	it('moves a held place to the place the file holds it after', () => {
		let map: ((pos: number) => number) | undefined;
		const opened = open(WINDOWS, false, { onLayout: (next?: (pos: number) => number) => { if (next) map = next; } });
		const held = WINDOWS.indexOf('after');
		caret(opened.view, 1, 0); press(opened.view, 'Enter');
		// The editor hands out a reader of held places, and a new line in this file is two characters there.
		expect(map).toBeDefined();
		expect(opened.stored()).toBe('\r\nintro\r\nmiddle\r\nTARGET\r\nafter\r\n');
		expect(map!(held)).toBe(opened.stored().indexOf('after'));
	});
});

describe('a tap on a cell of a table held in a Windows file', () => {
	const tableWith = (ending: string) => ['intro', 'middle', 'third', '', '| A | B |', '| --- | --- |', '| 11 | 22 |', '', 'after'].join(ending) + ending;
	it('offers the words of the cell at the place the file holds them', async () => {
		for (const raw of [tableWith('\r\n'), tableWith('\n')]) {
			const offered: { from: number; to: number; text: string }[] = [];
			const opened = open(raw, false, { reading: true, onSelect: (offer: never) => { if (offer) offered.push(offer); } });
			opened.view.dom.dispatchEvent(new PointerEvent('pointerdown', { pointerType: 'touch', bubbles: true }));
			clickCell(opened.view, 1, 0);
			// The tap draws the cell's contents and the offer is read from that selection a frame later.
			await vi.waitFor(() => expect(offered.length, JSON.stringify({ raw })).toBeGreaterThanOrEqual(1));
			expect(new Set(offered.map((offer) => `${offer.from}-${offer.to}`)).size).toBe(1);
			expect(opened.stored().slice(offered[0].from, offered[0].to)).toBe(offered[0].text.trim());
			expect(offered[0].text).toContain('11');
		}
	});
});

describe('an edit on one line of a file', () => {
	/** The file split into its lines, each with its own ending, so a change to one line shows as a change to one entry. */
	const linesOf = (text: string) => text.split(/(?<=\n)/);
	it.each([['every line Windows', 'one\r\ntwo\r\nthree\r\nfour\r\n'], ['some lines Windows', MIXED]])('%s: typing on the third line changes only that line', (_name, raw) => {
		const opened = open(raw, true);
		caret(opened.view, 3, 0); type(opened.view, 'X');
		const before = linesOf(raw), after = linesOf(opened.stored());
		expect(after).toHaveLength(before.length);
		const changed = before.map((line, n) => (line === after[n] ? -1 : n)).filter((n) => n >= 0);
		expect(changed).toEqual([2]);
		// The line it changed keeps the ending that file gave it.
		expect(after[2]).toBe(raw.startsWith('one\r\n') ? 'Xthree\r\n' : 'Xthree\n');
	});
});

describe('undoing a suggestion through the server in a Windows file', () => {
	it('carries the text the file holds, and puts the words back as they were', async () => {
		const history: [string, string][] = [];
		const opened = open(WINDOWS, false, { onSuggestionHistory: async (_entry: never, before: string, after: string) => { history.push([before, after]); return true; } });
		const accepted = WINDOWS.replace('TARGET', 'PROPOSED');
		accept(opened.view, accepted, 'e1', ['s1']); flushSync();
		press(opened.view, 'z', { ctrlKey: true });
		await new Promise((done) => setTimeout(done, 20)); flushSync();
		expect(history).toEqual([[accepted, WINDOWS]]);
		expect(opened.stored()).toBe(WINDOWS);
		expect(seen(opened.view)).toBe(WINDOWS.replace(/\r\n/g, '\n'));
	});
});

describe('the caret after an undo in a Windows file', () => {
	it('comes back to the place it was', () => {
		const opened = open(WINDOWS, true);
		caret(opened.view, 3, 0); type(opened.view, 'X');
		expect(place(opened.view)).toBe('3:1');
		press(opened.view, 'z', { ctrlKey: true }); flushSync();
		expect(opened.stored()).toBe(WINDOWS);
		expect(place(opened.view)).toBe('3:0');
	});
});

describe('another live text put under an open editor', () => {
	it('shows the words it holds and takes edits at the places the reader sees', () => {
		const opened = open(WINDOWS, true);
		const second = new Y.Doc().getText('t');
		second.insert(0, fileWith('OTHER', '\r\n'));
		opened.swap(second);
		expect(seen(opened.view)).toBe(fileWith('OTHER', '\n'));
		// Typed at the start of the third line, where the file holds three more characters than the editor shows above it.
		caret(opened.view, 3, 0); type(opened.view, 'X');
		expect(second.toString()).toBe(fileWith('OTHER', '\r\n').replace('OTHER', 'XOTHER'));
	});
});

describe('a lone `\\r` that an edit puts right before a `\\n`', () => {
	// Stored next to each other the two would read back as one break, a line fewer than the reader sees.
	const EDITS: [string, string, (view: EditorView) => void, string][] = [
		['Enter at the start of the line after it', 'a\rb\nc\n', (v) => { caret(v, 2, 0); press(v, 'Enter'); }, 'a\n\nb\nc\n'],
		['deleting the only words between them', 'a\rb\nc\nd\n', (v) => { caret(v, 2, 1); press(v, 'Backspace'); }, 'a\n\nc\nd\n'],
		['deleting the lines between them', 'a\rb\nc\nd\n', (v) => { caret(v, 2, 0, 3, 1); press(v, 'Backspace'); }, 'a\n\nd\n'],
		['typing between them, then deleting it all', 'a\rb\nc\nd\n', (v) => { caret(v, 2, 1); type(v, 'x'); press(v, 'Backspace'); press(v, 'Backspace'); }, 'a\n\nc\nd\n'],
	];
	describe.each([['live', true], ['plain', false]] as [string, boolean][])('%s', (_kind, live) => {
		it.each(EDITS)('%s keeps every line, and undo puts the file back', (_name, raw, run, shown) => {
			const { view, stored } = open(raw, live);
			run(view);
			expect(view.state.doc.toString()).toBe(shown);
			expect(shownAs(stored())).toBe(shown);
			const after = stored();
			undo(view);
			expect(stored()).toBe(raw);
			redo(view);
			expect(stored()).toBe(after);
			expect(shownAs(open(after, live).view.state.doc.toString())).toBe(shown);
		});
	});
	it('typing that changes no ending leaves no copy of the endings in the undo history', () => {
		const { view } = open(`a\rb\n${'line\r\n'.repeat(50)}`, false);
		caret(view, 2, 1);
		for (let n = 0; n < 40; n++) type(view, 'x');
		const { done } = view.state.field(historyField) as { done: { effects: readonly unknown[] }[] };
		expect(done.flatMap(({ effects }) => effects)).toEqual([]);
	});
	it('later typing is stored where the reader typed it, after someone else edits too', () => {
		const { view, text } = open('a\rb\nc\nd\n', true);
		caret(view, 2, 1); press(view, 'Backspace');
		text!.insert(text!.length, 'e'); flushSync();
		caret(view, 4, 0); type(view, 'X');
		expect(view.state.doc.toString()).toBe('a\n\nc\nXd\ne');
		expect(shownAs(text!.toString())).toBe('a\n\nc\nXd\ne');
	});
	it.each([1, 2, 3, 4].flatMap((seed) => [[seed, true], [seed, false]] as [number, boolean][]))('seed %i, live %s: random edits of a file with all three endings follow its LF twin', (seed, live) => {
		const next = random(seed * 53), raw = BODY.split('\n').map((line, n, all) => line + (n === all.length - 1 ? '' : ['\r', '\n', '\r\n'][Math.floor(next() * 3)])).join('');
		// Two breaks side by side may already read as one here, so the twin is what this file shows, not `BODY`.
		const lf = open(shownAs(raw), live), mixed = open(raw, live);
		for (let n = 0; n < 60; n++) {
			const was = mixed.stored(), run = step(next, lf.stored().split('\n'));
			run(lf.view); run(mixed.view);
			expect(mixed.view.state.doc.toString(), `seen, step ${n} after ${JSON.stringify(was)}`).toBe(lf.stored());
			expect(shownAs(mixed.stored()), `stored, step ${n} after ${JSON.stringify(was)}`).toBe(lf.stored());
		}
		for (let n = 0; n < 200 && mixed.stored() !== raw; n++) undo(mixed.view);
		expect(mixed.stored()).toBe(raw);
	}, 20_000);
});

describe('someone else changing how lines above end', () => {
	const RAW = 'one\r\ntwo\r\nthree\r\n';
	it.each([['and nothing else', ''], ['and adding words', '!']])('%s moves every held place with the text', (_name, added) => {
		const edited: number[] = [], laid: number[] = [], held = RAW.indexOf('three');
		const { view, text, props } = open(RAW, true, {
			onEdit: (changes: { mapPos(pos: number): number }) => { edited.push(changes.mapPos(held)); },
			onLayout: (map?: (pos: number) => number) => { if (map) laid.push(map(held)); },
		});
		text!.doc!.transact(() => { text!.delete(8, 1); text!.delete(3, 1); if (added) text!.insert(text!.length, added); }); flushSync();
		const now = 'one\ntwo\nthree\r\n' + added;
		expect(text!.toString()).toBe(now);
		expect(view.state.doc.toString()).toBe(shownAs(now));
		expect(edited).toEqual([now.indexOf('three')]);
		expect(laid).toEqual([now.indexOf('three')]);
		expect((props as { value: string }).value).toBe(now);
	});
	it('moves them the other way when the lines above become Windows ones', () => {
		const edited: number[] = [];
		const { text } = open('one\ntwo\nthree', true, { onEdit: (changes: { mapPos(pos: number): number }) => { edited.push(changes.mapPos(8)); } });
		text!.doc!.transact(() => { text!.insert(7, '\r'); text!.insert(3, '\r'); }); flushSync();
		expect(edited).toEqual([text!.toString().indexOf('three')]);
	});
	it('a caret that only moves reports no edit', () => {
		const onEdit = vi.fn(), { view } = open(RAW, true, { onEdit });
		caret(view, 2, 1);
		expect(onEdit).not.toHaveBeenCalled();
	});
});

describe('a suggestion in a Windows file', () => {
	const suggested = (raw: string, insert: string) => {
		const from = raw.indexOf('two'), to = raw.indexOf('three') + 5;
		return { highlights: [{ from, to, id: 's1', suggestion: { quote: raw.slice(from, to), insert, color: '#8b5cf6', inline: true } }] };
	};
	it.each([['live', true], ['plain', false]] as [string, boolean][])('%s: across two lines, it stays drawn through typing elsewhere, as in an LF file', (_kind, live) => {
		const parts = (view: EditorView) => ({
			struck: [...view.dom.querySelectorAll('.cm-suggestion-del')].map((el) => el.textContent),
			insert: view.dom.querySelector('.cm-suggestion-insert')?.getAttribute('data-insert'),
		});
		const windows = open(CRLF, live, suggested(CRLF, 'new\r\nwords')), twin = open(LF, live, suggested(LF, 'new\nwords'));
		expect(parts(twin.view)).toEqual({ struck: ['two', 'three'], insert: 'new\nwords' });
		expect(parts(windows.view)).toEqual(parts(twin.view));
		for (const { view } of [windows, twin]) { caret(view, 4, -1); type(view, 'X'); }
		expect(parts(twin.view).struck).toEqual(['two', 'three']);
		expect(parts(windows.view)).toEqual(parts(twin.view));
	});
});

describe('an agent’s comment arriving in a Windows file', () => {
	it('is swept over its own words', async () => {
		const { arrivalSelectIn } = await import('$lib/cm/typed-reveal-arrival');
		const { typedReveals } = await import('$lib/cm/typed-reveal-state');
		for (const raw of [CRLF, MIXED, LF]) {
			const { view, host } = open(raw, true), from = raw.indexOf('four');
			expect(arrivalSelectIn(host, { key: 'c1', threadId: 't', name: 'A', color: '#8b5cf6', from, to: from + 4, sweepMs: 100, holdMs: 100 })).not.toBeNull();
			const { select } = view.state.field(typedReveals)[0];
			expect(view.state.sliceDoc(select!.from, select!.to)).toBe('four');
		}
	});
	it('a suggestion of several lines is typed with the line breaks its committed one is drawn with', async () => {
		const { arrivalSelectIn } = await import('$lib/cm/typed-reveal-arrival');
		const { typedReveals } = await import('$lib/cm/typed-reveal-state');
		const { view, host } = open(CRLF, true), from = CRLF.indexOf('four');
		void arrivalSelectIn(host, { key: 's1', threadId: 't', name: 'A', color: '#8b5cf6', from, to: from + 4, sweepMs: 100, holdMs: 100, insert: 'new\r\nwords' });
		const [preview] = view.state.field(typedReveals)[0].previews;
		expect(preview.text).toBe('new\nwords');
		expect(view.state.sliceDoc(preview.from!, preview.to!)).toBe('four');
	});
});
