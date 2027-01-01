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
/** The places the caret can be: a drawn picture is one unit to the editor, which never puts a caret or an end of a selection in it. */
function places(text: string) {
	const picture = '![tree](img/tree.png)', from = text.indexOf(picture);
	return [...Array(text.length + 1).keys()].filter((at) => from < 0 || at <= from || at >= from + picture.length);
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
			const view = mount(text), left = read(letters.filter(({ at }) => at < from || at >= to)), label = `${done} ${from} to ${to}`;
			expect(() => view.dispatch({ changes: { from, to, insert }, userEvent: insert ? 'input.type' : 'delete.selection' }), label).not.toThrow();
			const after = shown(view);
			expect(after, label).not.toMatch(BROKEN);
			// The quotes around a title are drawn and stay with the address, so a stretch that ends at one leaves it.
			// An `<address>` cut so short that it is no address any more is plain text, brackets and all.
			if (!titled) expect(after.replace(bare ? /[X<>]/g : 'X', ''), label).toBe(left);
			view.destroy();
		}
	});

	it('takes one letter, or one picture, when Backspace or Delete is pressed anywhere the caret rests', () => {
		for (const name of ['Backspace', 'Delete']) for (const at of places(text)) {
			const view = mount(text), before = shown(view), drawn = pictures(view), label = `${name} after a press at ${at}`;
			view.dispatch({ selection: EditorSelection.cursor(at), userEvent: 'select.pointer' });
			const rests = view.state.selection.main.head, letters = onScreen(view);
			const takes = letters.some((letter) => (name === 'Backspace' ? letter.at < rests : letter.at >= rests));
			view.contentDOM.dispatchEvent(new KeyboardEvent('keydown', { key: name, bubbles: true, cancelable: true }));
			const after = shown(view).replace(/[<>]/g, '');
			expect(after, label).not.toMatch(BROKEN);
			expect(before.length - after.length + drawn - pictures(view), label).toBe(takes ? 1 : 0);
		}
	});
});

describe('the press that opens a table cell', () => {
	/** Opens the cell holding `text` with a press the browser places at `at` in it. */
	function openAt(text: string, at: number) {
		const rig = build(`| Row | Notes |\n| --- | --- |\n| One | ${text} |\n`, [IMAGES]);
		rigs.push(rig);
		const landed = vi.spyOn(EditorView.prototype, 'posAtCoords').mockReturnValue(at);
		clicked(rig, rig.view.dom.querySelector('table')!.rows[1].cells[1]);
		landed.mockRestore();
		return rig;
	}

	it('leaves the caret after the link from the end of its name and from every place in its address, as a press in a line does', () => {
		const text = TEXTS['a link'], end = text.indexOf(' now');
		for (let at = text.indexOf(']'); at <= end; at++) {
			const rig = openAt(text, at), editor = cellEditor(rig)!;
			editor.dispatch({ ...editor.state.replaceSelection('X'), userEvent: 'input.type' });
			expect(cellText(rig), `pressed at ${at}`).toBe(`${text.slice(0, end)}X now`);
		}
	});

	it.each(Object.entries(TEXTS))('shows what is typed beside %s, wherever in the cell it lands', (_name, text) => {
		for (const at of places(text)) {
			const rig = openAt(text, at), editor = cellEditor(rig)!, before = shown(editor);
			editor.dispatch({ ...editor.state.replaceSelection('X'), userEvent: 'input.type' });
			expect(shown(editor), `pressed at ${at}`).toContain('X');
			expect(shown(editor).replace('X', ''), `pressed at ${at}`).toBe(before);
			expect(cellText(rig).replace('X', ''), `pressed at ${at}`).toBe(text);
		}
	});
});
