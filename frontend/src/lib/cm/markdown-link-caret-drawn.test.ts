import { afterEach, describe, expect, it, vi } from 'vitest';
import { defaultKeymap } from '@codemirror/commands';
import { markdown } from '@codemirror/lang-markdown';
import { forceParsing } from '@codemirror/language';
import { EditorSelection, EditorState } from '@codemirror/state';
import { EditorView, keymap } from '@codemirror/view';
import { GFM } from '@lezer/markdown';
import { imageContext } from './markdown-image';
import { markdownLivePreview } from './markdown-live';
import type { Rig } from './typed-reveal-rig';
import { build, cellEditor, cellText, cleanup, clicked } from './widget-cell-rig';

/**
 * The caret and delete rules beside an address, held to what the editor draws: every place a press can land and every range a
 * delete can take, compared with the text on screen before and after. Nothing here knows how the rules find an address.
 */

const IMAGES = imageContext.of(() => ({ docPath: '/ws/notes/plan.md', projectId: 'p1', token: 't' }));
const views: EditorView[] = [], rigs: Rig[] = [];
afterEach(() => {
	for (const view of views.splice(0)) view.destroy();
	for (const rig of rigs.splice(0)) rig.view.destroy();
	cleanup();
	document.body.innerHTML = '';
	vi.restoreAllMocks();
});

/** The addresses are short because every stretch of each text is tried, and one place inside an address is like the next. */
const TEXTS = {
	'a link': 'See [shop](b.md) now',
	'a link with nothing around it': '[shop](b.md)',
	'a link with a title': 'See [shop](b.md "Our") now',
	'two links side by side': '[one](b.md)[two](d.md)',
	'an address in brackets': 'See <https://a.b> now',
	'a picture shown as a link': 'See ![tree](https://a.b) now',
	'a drawn picture': 'See ![tree](img/tree.png) now',
	'a drawn picture inside a link': 'See [![tree](img/tree.png)](b.md) now',
};

function mount(doc: string) {
	const view = new EditorView({ parent: document.body, state: EditorState.create({ doc, extensions: [markdown({ extensions: GFM }), markdownLivePreview, keymap.of(defaultKeymap), IMAGES] }) });
	views.push(view);
	if (!forceParsing(view, doc.length, 1_000)) throw new Error('markdown parser did not finish');
	return view;
}

/** The characters on screen, each with its place in the text. */
function onScreen(view: EditorView): Array<{ at: number; letter: string }> {
	const letters: Array<{ at: number; letter: string }> = [], walker = document.createTreeWalker(view.contentDOM, NodeFilter.SHOW_TEXT);
	for (let node = walker.nextNode(); node; node = walker.nextNode()) {
		const from = view.posAtDOM(node, 0);
		[...node.textContent!].forEach((letter, n) => letters.push({ at: from + n, letter }));
	}
	return letters;
}
const read = (letters: Array<{ letter: string }>) => letters.map(({ letter }) => letter).join('');
const shown = (view: EditorView) => { forceParsing(view, view.state.doc.length, 1_000); return read(onScreen(view)); };
const pictures = (view: EditorView) => view.contentDOM.querySelectorAll('.cm-md-image').length;
/** Markdown that reaches the screen only when a link or picture has been broken. */
const BROKEN = /[[\]()!]/;
/** A link or picture with no name and no title: its address is in the file with nothing on screen to show it. */
const UNSEEN = /\[\]\(\S+( "")?\)/;
const PICTURE = '![tree](img/tree.png)';
/** Drawn, but part of the address to a reader's edit: the quotes around a title with the space before them, and `<` and `>`. */
const isMark = (text: string, at: number) => /[<>"]/.test(text[at]) || text.startsWith(' "', at);
/** What one Backspace or Delete can take, in order: each drawn letter that is not a mark, and each drawn picture whole, with the link that holds nothing else. */
function takeable(text: string, view: EditorView): Array<{ at: number; source: string }> {
	const letters = onScreen(view).filter(({ at, letter }) => text[at] === letter && !isMark(text, at)).map(({ at, letter }) => ({ at, source: letter }));
	const linked = `[${PICTURE}](b.md)`, picture = { at: text.indexOf(PICTURE), source: text.includes(linked) ? linked : PICTURE };
	return pictures(view) ? [...letters, picture].sort((a, b) => a.at - b.at) : letters;
}
/** Presses a delete key, then types back what it should have taken: the text is as it was, or the key took something else or left the caret elsewhere. */
function expectUndoneByRetyping(view: EditorView, name: string, label: string) {
	const text = view.state.doc.toString(), rests = view.state.selection.main.head, units = takeable(text, view);
	const unit = name === 'Backspace' ? units.filter(({ at }) => at < rests).at(-1) : units.find(({ at }) => at >= rests);
	view.contentDOM.dispatchEvent(new KeyboardEvent('keydown', { key: name, bubbles: true, cancelable: true }));
	if (!unit) {
		expect(view.state.doc.toString(), label).toBe(text);
		expect(view.state.selection.main.head, `${label}, the caret`).toBe(rests);
		return;
	}
	expect(view.state.doc.length, label).toBe(text.length - unit.source.length);
	expect(shown(view).replace(/[<>]/g, ''), label).not.toMatch(BROKEN);
	view.dispatch({ ...view.state.replaceSelection(unit.source), userEvent: 'input.type' });
	expect(view.state.doc.toString(), label).toBe(text);
}
/** Presses a delete key until all the text is gone. An `<address>` cut short is plain text, so one of its brackets can be left, in sight, on the caret's other side. */
function expectErased(view: EditorView, name: string) {
	for (let presses = view.state.doc.length; presses > 0; presses--) {
		view.contentDOM.dispatchEvent(new KeyboardEvent('keydown', { key: name, bubbles: true, cancelable: true }));
		forceParsing(view, view.state.doc.length, 1_000);
		expect(view.state.doc.toString()).not.toMatch(UNSEEN);
	}
	expect(view.state.doc.toString().replace(/[<>]/, '')).toBe('');
}
/** The places the caret can be: a drawn picture is one unit to the editor, which never puts a caret or an end of a selection in it. */
function places(text: string) {
	const from = text.indexOf(PICTURE);
	return [...Array(text.length + 1).keys()].filter((at) => from < 0 || at <= from || at >= from + PICTURE.length);
}

describe.each(Object.entries(TEXTS))('beside %s', (_name, text) => {
	it('shows what is typed after a press anywhere, and changes nothing else', () => {
		for (const at of places(text)) {
			const view = mount(text), before = shown(view), drawn = pictures(view);
			view.dispatch({ selection: { anchor: at }, userEvent: 'select.pointer' });
			view.dispatch({ ...view.state.replaceSelection('X'), userEvent: 'input.type' });
			const after = shown(view);
			expect(after, `pressed at ${at}`).toContain('X');
			expect(after.replace('X', ''), `pressed at ${at}`).toBe(before);
			expect(view.state.doc.toString().replace('X', ''), `pressed at ${at}`).toBe(text);
			expect(pictures(view), `pressed at ${at}`).toBe(drawn);
		}
	});

	it.each([['deleted', ''], ['typed over', 'X']])('takes only what was selected on screen when any stretch is %s, and breaks nothing', (done, insert) => {
		const titled = text.includes('"'), bare = text.includes('<'), letters = onScreen(mount(text));
		for (const from of places(text)) for (const to of places(text).filter((at) => at > from)) {
			// The quotes around a title stay with the address: they go only when the whole link does. Typing over the name keeps the link.
			const whole = titled && from <= text.indexOf('[') + (insert ? 0 : 1) && to >= text.indexOf('")');
			const stays = ({ at }: { at: number }) => (titled && isMark(text, at) ? !whole : at < from || at >= to);
			const view = mount(text), left = read(letters.filter(stays)), label = `${done} ${from} to ${to}`;
			expect(() => view.dispatch({ changes: { from, to, insert }, userEvent: insert ? 'input.type' : 'delete.selection' }), label).not.toThrow();
			const after = shown(view);
			expect(after, label).not.toMatch(BROKEN);
			if (insert) expect(after, label).toContain(insert);
			else expect(view.state.doc.toString(), label).not.toMatch(UNSEEN);
			// An `<address>` cut so short that it is no address any more is plain text, brackets and all.
			expect(after.replace(bare ? /[X<>]/g : 'X', ''), label).toBe(left);
			view.destroy();
		}
	});

	// A press never rests at the end of a name, and an arrow key does, so the caret is put in each place both ways.
	it.each(['Backspace', 'Delete'])('takes the letter or picture beside the caret on %s, or nothing at all, wherever the caret rests', (name) => {
		for (const userEvent of ['select.pointer', 'select']) for (const at of places(text)) {
			const view = mount(text);
			view.dispatch({ selection: EditorSelection.cursor(at), userEvent });
			expectUndoneByRetyping(view, name, `${name} after ${userEvent} at ${at}`);
		}
	});

	it.each(['Backspace', 'Delete'])('can be erased to nothing with %s alone, with no address left out of sight on the way', (name) => {
		const view = mount(text);
		view.dispatch({ selection: EditorSelection.cursor(name === 'Backspace' ? text.length : 0), userEvent: 'select' });
		expectErased(view, name);
	});
});

/** Names holding markdown that is hidden, or drawn as nothing, so what is left in the text says little about what is left on screen. */
const NAMES = ['*x*', '***x***', '**`x`**', '~~x~~', '*x* y', '*x*~~y~~', '![](https://a.b)x', 'x![](https://a.b)', 'x *![](https://a.b)*', '![](https://a.b "T")x', `${PICTURE}x`, 'x ', ' x', '\\*', '<b>x</b>',
	// Marks that are drawn until the letter beside them goes, and then are not.
	'*![](https://a.b)*x', 'x**![](https://a.b)**', '~~![](https://a.b)~~x',
	// A mark that is hidden until the one it pairs with goes, and then is drawn.
	'`![](https://a.b)`'];

/** Deletes every stretch of a link's name: the link stays while something drawn of it is left that the text without the stretch still draws, and goes otherwise. */
function expectNoneUnseen(name: string, open: (text: string) => EditorView) {
	const text = `See [${name}](b.md) now`, start = text.indexOf('[') + 1, end = start + name.length, web = text.indexOf('https');
	// One place inside a picture's address stands for the rest of them.
	const rests = places(text).filter((at) => at >= start && at <= end && (web < 0 || at <= web + 1 || at >= web + 'https://a.b'.length));
	for (const from of rests) for (const to of rests.filter((at) => at > from)) {
		const view = open(text), label = `${text}, ${from} to ${to}`;
		const stays = onScreen(view).some(({ at, letter }) => at >= start && at < end && (at < from || at >= to) && text[at] === letter && !/[\s"]/.test(letter)) || (pictures(view) > 0 && from > text.indexOf(PICTURE));
		view.dispatch({ changes: { from, to }, userEvent: 'delete.selection' });
		const saved = view.state.doc.toString(), drawn = (rest: EditorView) => shown(rest).replace(/^See | now$/g, '').trim() || pictures(rest);
		if (saved !== 'See  now') expect(drawn(view), label).toBeTruthy();
		else if (stays) expect(drawn(open(text.slice(0, from) + text.slice(to))), label).toBeFalsy();
		if (!stays) expect(saved, label).toBe('See  now');
	}
}

it.each(NAMES)('leaves no link out of sight when any stretch of the name %s is deleted', (name) => expectNoneUnseen(name, mount));

/** A link's name beside another link: drawn, hidden or empty. */
const BESIDE = ['x', '*x*', '![](https://a.b)x', '', '![](https://a.b)'];

it.each(BESIDE.flatMap((one) => BESIDE.map((two) => [one, two])))('saves a link exactly as it was when a delete takes any stretch of the one beside it: [%s] and [%s]', (one, two) => {
	const first = `[${one}](a.md)`, second = `[${two}](b.md)`, text = `See ${first}${second} now`, middle = 'See '.length + first.length;
	for (const [link, name] of [['See '.length, one], [middle, two]] as const) {
		// From before the link to its name's end, and its own end. One place inside a picture's address stands for the rest of them.
		const web = name.indexOf('https'), rests = [0, ...[...Array(name.length + 1).keys()].filter((at) => web < 0 || at <= web + 1 || at >= web + 'https://a.b'.length).map((at) => at + 1), name.length + '[](a.md)'.length];
		for (const from of rests) for (const to of rests.filter((at) => at > from)) {
			const view = mount(text);
			view.dispatch({ changes: { from: link + from, to: link + to }, userEvent: 'delete.selection' });
			const left = view.state.doc.toString(), label = `${text}, ${link + from} to ${link + to}`;
			if (link === middle) expect(left.startsWith(`See ${first}`), `${label}: ${left}`).toBe(true);
			else expect(left.endsWith(`${second} now`), `${label}: ${left}`).toBe(true);
			view.destroy();
		}
	}
});

it.each([['before', `${PICTURE}[x](b.md)`], ['after', `[x](b.md)${PICTURE}`]])('takes the whole link when its name is deleted with a drawn picture right %s it', (_side, pair) => {
	const view = mount(`See ${pair} now`), at = view.state.doc.toString().indexOf('[x]') + 1;
	view.dispatch({ changes: { from: at, to: at + 1 }, userEvent: 'delete.selection' });
	expect(view.state.doc.toString()).toBe(`See ${PICTURE} now`);
});

describe('in a table cell', () => {
	it.each(NAMES)('leaves no link out of sight when any stretch of the name %s is deleted', (name) => expectNoneUnseen(name, (text) => cellEditor(openAt(text, 0))!));

	/** Opens the cell holding `text` with a press the browser places at `at` in it. */
	function openAt(text: string, at: number) {
		const rig = build(`| Row | Notes |\n| --- | --- |\n| One | ${text} |\n`, [IMAGES]);
		rigs.push(rig);
		const landed = vi.spyOn(EditorView.prototype, 'posAtCoords').mockReturnValue(at);
		clicked(rig, rig.view.dom.querySelector('table')!.rows[1].cells[1]);
		landed.mockRestore();
		return rig;
	}

	it('leaves the caret after the link when the press that opens the cell is at the end of its name or in its address', () => {
		const text = TEXTS['a link'], end = text.indexOf(' now');
		for (let at = text.indexOf(']'); at <= end; at++) {
			const rig = openAt(text, at), editor = cellEditor(rig)!;
			editor.dispatch({ ...editor.state.replaceSelection('X'), userEvent: 'input.type' });
			expect(cellText(rig), `pressed at ${at}`).toBe(`${text.slice(0, end)}X now`);
		}
	});

	it.each(Object.entries(TEXTS))('takes the letter or picture beside the caret, or nothing at all, on a delete key beside %s', (_name, text) => {
		for (const name of ['Backspace', 'Delete']) for (const at of places(text)) {
			const editor = cellEditor(openAt(text, 0))!;
			editor.dispatch({ selection: EditorSelection.cursor(at), userEvent: 'select' });
			expectUndoneByRetyping(editor, name, `${name} at ${at}`);
		}
	});

	it.each(Object.entries(TEXTS))('can be erased to nothing with a delete key alone beside %s', (_name, text) => {
		for (const name of ['Backspace', 'Delete']) {
			const rig = openAt(text, 0), editor = cellEditor(rig)!;
			editor.dispatch({ selection: EditorSelection.cursor(name === 'Backspace' ? text.length : 0), userEvent: 'select' });
			expectErased(editor, name);
			expect(cellText(rig)?.replace(/[<>]/, '') ?? '', name).toBe('');
		}
	});

	it('leaves the caret in an address being typed by hand', () => {
		const rig = openAt('[shop]()', 0), editor = cellEditor(rig)!;
		editor.dispatch({ selection: { anchor: '[shop]('.length }, filter: false });
		for (const letter of 'b.md') editor.dispatch({ ...editor.state.replaceSelection(letter), userEvent: 'input.type' });
		expect(cellText(rig)).toBe('[shop](b.md)');
	});

	it.each(Object.entries(TEXTS))('shows what is typed beside %s, wherever the press that opens the cell lands', (_name, text) => {
		for (const at of places(text)) {
			const rig = openAt(text, at), editor = cellEditor(rig)!, before = shown(editor);
			editor.dispatch({ ...editor.state.replaceSelection('X'), userEvent: 'input.type' });
			expect(shown(editor), `pressed at ${at}`).toContain('X');
			expect(shown(editor).replace('X', ''), `pressed at ${at}`).toBe(before);
			expect(cellText(rig).replace('X', ''), `pressed at ${at}`).toBe(text);
		}
	});
});
