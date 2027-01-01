import { afterEach, describe, expect, it, vi } from 'vitest';
import { defaultKeymap } from '@codemirror/commands';
import { markdown } from '@codemirror/lang-markdown';
import { forceParsing } from '@codemirror/language';
import { EditorSelection, EditorState, type Extension } from '@codemirror/state';
import { EditorView, keymap } from '@codemirror/view';
import { GFM } from '@lezer/markdown';
import { linkOpener, showAutolinkMarks } from './markdown-link';
import { markdownLivePreview } from './markdown-live';

const views: EditorView[] = [];
afterEach(() => { for (const view of views.splice(0)) view.destroy(); });

const LINK = '[shop](https://a.example/b)';

/** A document with `|` where the caret starts; the mark is taken out. */
function mount(marked: string, extra: Extension = []) {
	const at = marked.indexOf('|'), doc = marked.replace('|', '');
	const view = new EditorView({
		parent: document.body,
		state: EditorState.create({ doc, selection: { anchor: Math.max(at, 0) }, extensions: [markdown({ extensions: GFM }), markdownLivePreview, keymap.of(defaultKeymap), extra] }),
	});
	views.push(view);
	if (!forceParsing(view, doc.length, 1_000)) throw new Error('markdown parser did not finish');
	return view;
}

/** The document with its selection drawn in: `|` at a caret, `<` and `>` around a range. */
function drawn(view: EditorView) {
	const { from, to, empty } = view.state.selection.main, text = view.state.doc.toString();
	return empty ? `${text.slice(0, from)}|${text.slice(from)}` : `${text.slice(0, from)}<${text.slice(from, to)}>${text.slice(to)}`;
}

const press = (view: EditorView, anchor: number, head = anchor) => view.dispatch({ selection: EditorSelection.single(anchor, head), userEvent: 'select.pointer' });
const arrowTo = (view: EditorView, at: number) => view.dispatch({ selection: { anchor: at }, userEvent: 'select' });
const key = (view: EditorView, name: string, init: KeyboardEventInit = {}) => view.contentDOM.dispatchEvent(new KeyboardEvent('keydown', { key: name, bubbles: true, cancelable: true, ...init }));
/** Types letters at the caret one at a time, as the editor's own input does. */
const type = (view: EditorView, text: string) => { for (const letter of text) view.dispatch({ ...view.state.replaceSelection(letter), userEvent: 'input.type' }); };
/** A selection made with Shift and the arrow keys. */
const extend = (view: EditorView, head: number) => view.dispatch({ selection: EditorSelection.single(view.state.selection.main.anchor, head), userEvent: 'select' });

describe('a press beside a link', () => {
	it('leaves the caret after the link from every place its hidden address holds, the end of the name included', () => {
		const view = mount(`See ${LINK} now`), nameEnd = 'See [shop'.length, end = `See ${LINK}`.length;
		for (let at = nameEnd; at <= end; at++) {
			press(view, 0);
			press(view, at);
			expect(drawn(view), `pressed at ${at}`).toBe(`See ${LINK}| now`);
		}
	});

	it('leaves the caret where it was pressed in the name and outside the link', () => {
		const view = mount(`See ${LINK} now`);
		for (const at of [0, 4, 6, 'See [sho'.length, `See ${LINK} `.length, view.state.doc.length]) {
			press(view, at);
			expect(view.state.selection.main.head).toBe(at);
		}
	});

	it('does not select the address when the press and the release fall on different places in it', () => {
		const view = mount(`- Item ${LINK}`), name = '- Item [shop'.length, end = view.state.doc.length;
		for (const [down, up] of [[name, name + 2], [name + 2, end], [end, name + 2], [name, end], [end, name]]) {
			press(view, down, up);
			expect(drawn(view), `${down} to ${up}`).toBe(`- Item ${LINK}|`);
		}
	});

	it('keeps the address whole when a drag starts or ends in it', () => {
		const view = mount(`See ${LINK} now`), inside = 'See [shop]('.length;
		press(view, inside, view.state.doc.length);
		expect(drawn(view)).toBe(`See ${LINK}< now>`);
		press(view, inside, 'See [sh'.length);
		expect(drawn(view)).toBe('See [sh<op>](https://a.example/b) now');
		expect(view.state.selection.main.head).toBe('See [sh'.length);
		press(view, 0, inside);
		expect(drawn(view)).toBe(`<See ${LINK}> now`);
	});

	it('keeps the address whole when a drag starts or ends exactly at either edge of it', () => {
		const view = mount(`See ${LINK} now`), nameEnd = 'See [shop'.length, end = `See ${LINK}`.length;
		press(view, end, 'See [sh'.length);
		expect(drawn(view)).toBe('See [sh<op>](https://a.example/b) now');
		press(view, nameEnd, view.state.doc.length);
		expect(drawn(view)).toBe(`See ${LINK}< now>`);
		press(view, 0, nameEnd);
		expect(drawn(view)).toBe(`<See ${LINK}> now`);
	});

	it('treats a picture, a bold link and a link in a list the same', () => {
		for (const [before, link] of [['', '![tree](tree.png)'], ['**', LINK], ['- ', LINK]]) {
			const view = mount(`${before}${link}${before === '**' ? '**' : ''} end`);
			press(view, before.length + link.indexOf('](') + 2);
			expect(view.state.selection.main.head, link).toBe(before.length + link.length);
		}
	});

	it('leaves a title, which is drawn, open to a press', () => {
		const text = '[shop](https://a.example "Our shop") end', view = mount(text), title = text.indexOf('Our');
		press(view, title + 2);
		expect(view.state.selection.main.head).toBe(title + 2);
		press(view, text.indexOf('https') + 3);
		expect(view.state.selection.main.head).toBe(title);
		press(view, text.indexOf('")') + 1);
		expect(view.state.selection.main.head).toBe(text.indexOf(' end'));
	});

	it('leaves text with no hidden address alone', () => {
		for (const text of ['[shop][ref] end', '[shop] end', 'a (b) c', 'https://a.example end']) {
			const view = mount(text);
			for (let at = 0; at <= text.length; at++) {
				press(view, at);
				expect(view.state.selection.main.head, `${text} at ${at}`).toBe(at);
			}
		}
	});
});

describe('the keyboard beside a link', () => {
	it('steps over the address with one arrow press, either way', () => {
		const view = mount(`See [shop|](https://a.example/b) now`), nameEnd = view.state.selection.main.head;
		arrowTo(view, nameEnd + 1);
		expect(drawn(view)).toBe(`See ${LINK}| now`);
		arrowTo(view, view.state.selection.main.head - 1);
		expect(drawn(view)).toBe('See [shop|](https://a.example/b) now');
	});

	it('stays after the link when End is pressed there, wherever in the address the editor places the end of the line', () => {
		for (const text of [LINK, `${LINK}[two](https://c.example/d)`, '[shop](https://a.example/b "Our shop")']) for (let at = text.lastIndexOf(text.endsWith('")') ? '")' : '](') + 1; at <= text.length; at++) {
			const view = mount(`${text}|`);
			view.dispatch({ selection: EditorSelection.create([EditorSelection.cursor(at, -1)]), userEvent: 'select' });
			expect(drawn(view), `placed at ${at}`).toBe(`${text}|`);
		}
	});

	it('comes to rest after the link from another line', () => {
		const view = mount(`${LINK}\nbelow the li|nk`);
		arrowTo(view, LINK.indexOf('a.ex'));
		expect(drawn(view)).toBe(`${LINK}|\nbelow the link`);
	});

	it('deletes the last letter of the name on Backspace after the link, and the address stays whole', () => {
		const view = mount(`See ${LINK}| now`);
		key(view, 'Backspace');
		expect(drawn(view)).toBe('See [sho|](https://a.example/b) now');
		key(view, 'Backspace');
		expect(drawn(view)).toBe('See [sh|](https://a.example/b) now');
	});

	it('deletes the last word of the name on a word delete after the link, and the address stays whole', () => {
		const view = mount('See [the shop](https://a.example/b)|');
		key(view, 'Backspace', { ctrlKey: true });
		expect(drawn(view)).toBe('See [the |](https://a.example/b)');
	});

	it('deletes the first letter after the link on Delete at the end of its name, and nothing when none follows', () => {
		const view = mount('See [shop|](https://a.example/b) now');
		key(view, 'Delete');
		expect(drawn(view)).toBe(`See ${LINK}|now`);
		const last = mount('See [shop|](https://a.example/b)');
		key(last, 'Delete');
		expect(last.state.doc.toString()).toBe(`See ${LINK}`);
	});

	it('deletes to the end of the line from the end of a name without taking the address', () => {
		const view = mount('See [shop|](https://a.example/b) now');
		view.dispatch({ changes: { from: 'See [shop'.length, to: view.state.doc.length }, userEvent: 'delete.forward' });
		expect(view.state.doc.toString()).toBe(`See ${LINK}`);
	});

	it('takes only drawn letters when a Shift selection that reaches into the address is deleted or typed over', () => {
		for (const over of [false, true]) {
			const view = mount(`See ${LINK}| now`);
			extend(view, view.state.selection.main.head - 1);
			expect(drawn(view), 'one press steps the whole address').toBe('See [shop<](https://a.example/b)> now');
			extend(view, view.state.selection.main.head - 1);
			if (over) type(view, 'w'); else key(view, 'Backspace');
			expect(drawn(view)).toBe(over ? 'See [show|](https://a.example/b) now' : 'See [sho|](https://a.example/b) now');
			const forward = mount('See [shop|](https://a.example/b) now');
			extend(forward, `See ${LINK} n`.length);
			if (over) type(forward, 'k'); else key(forward, 'Delete');
			expect(drawn(forward)).toBe(over ? `See ${LINK}k|ow` : `See ${LINK}|ow`);
		}
	});

	it('takes the whole link when everything drawn of it is deleted', () => {
		for (const to of ['See [shop'.length, 'See [shop]('.length, `See ${LINK}`.length]) {
			const view = mount(`See ${LINK} now`);
			view.dispatch({ selection: { anchor: 2, head: to } });
			key(view, 'Backspace');
			expect(drawn(view)).toBe('Se| now');
		}
	});

	it('keeps the column Up and Down are heading for', () => {
		const view = mount(`${LINK}\nbelow the li|nk`);
		view.dispatch({ selection: EditorSelection.create([EditorSelection.cursor(LINK.indexOf('a.ex'), 1, undefined, 300)]), userEvent: 'select' });
		expect(view.state.selection.main).toMatchObject({ head: LINK.length, goalColumn: 300 });
	});

	it('opens the link on Alt-Enter with the caret a press leaves after it', () => {
		const open = vi.fn(), view = mount(`See ${LINK}`, linkOpener.of(open));
		press(view, view.state.doc.length - 3);
		key(view, 'Enter', { altKey: true });
		expect(open).toHaveBeenCalledWith('https://a.example/b');
	});

	it('leaves the caret where it is when a delete key has no command or finds nothing to take', () => {
		for (const [marked, name, init] of [
			[`See ${LINK}| now`, 'Backspace', { ctrlKey: true, altKey: true }],
			[`See [|shop](https://a.example/b) now`, 'Backspace', { ctrlKey: true, altKey: true }],
			[`See [shop|](https://a.example/b) now`, 'Delete', { ctrlKey: true, altKey: true }],
			['[|shop](https://a.example/b)', 'Backspace', {}],
			['# [shop|](https://a.example/b)', 'Delete', {}],
		] as const) {
			const view = mount(marked);
			key(view, name, init);
			expect(drawn(view), `${name} in ${marked}`).toBe(marked);
		}
	});

	it('leaves Backspace as it is elsewhere, at the start of the document and over a selection too', () => {
		const view = mount(`See ${LINK} |now`);
		key(view, 'Backspace');
		expect(drawn(view)).toBe(`See ${LINK}|now`);
		const start = mount(`|${LINK}`);
		key(start, 'Backspace');
		expect(start.state.doc.toString()).toBe(LINK);
		const range = mount(`See ${LINK} now`);
		range.dispatch({ selection: { anchor: `See ${LINK}`.length, head: range.state.doc.length } });
		key(range, 'Backspace');
		expect(range.state.doc.toString()).toBe(`See ${LINK}`);
	});
});

describe('beside an address in <brackets>, which hides only its closing bracket', () => {
	const TEXT = 'See <https://a.example/b>';

	it('types after the brackets, wherever beside them the caret was put', () => {
		const ways: Array<(view: EditorView) => void> = [
			(view) => press(view, TEXT.length - 1),
			(view) => press(view, TEXT.length),
			(view) => { arrowTo(view, TEXT.length - 2); arrowTo(view, TEXT.length - 1); },
		];
		for (const put of ways) {
			const view = mount(TEXT);
			put(view);
			type(view, ' kept');
			expect(drawn(view)).toBe(`${TEXT} kept|`);
		}
	});

	it('steps back over the last letter, and Backspace deletes it', () => {
		const view = mount(`${TEXT}|`);
		arrowTo(view, TEXT.length - 1);
		expect(drawn(view)).toBe('See <https://a.example/|b>');
		press(view, TEXT.length);
		key(view, 'Backspace');
		expect(drawn(view)).toBe('See <https://a.example/|>');
	});

	it('leaves an email draft alone, where the brackets are drawn', () => {
		const text = 'Ana <ana@a.example>', view = mount(text, showAutolinkMarks.of(true));
		press(view, text.length - 1);
		expect(view.state.selection.main.head).toBe(text.length - 1);
		press(view, text.length);
		key(view, 'Backspace');
		expect(view.state.doc.toString()).toBe('Ana <ana@a.example');
	});
});

describe('an edit', () => {
	it('keeps the caret it sets, so an address typed by hand goes on being typed', () => {
		const view = mount('See [shop](|) now');
		for (const letter of 'https://a.example/b') {
			const at = view.state.selection.main.head;
			view.dispatch({ changes: { from: at, insert: letter }, selection: { anchor: at + 1 }, userEvent: 'input.type' });
		}
		expect(drawn(view)).toBe('See [shop](https://a.example/b|) now');
	});

	it('lets an address being typed by hand be corrected by hand', () => {
		const view = mount('See [shop](https://a.examplee|) now');
		view.dispatch({ selection: { anchor: 'See [shop](https://a.examplee'.length }, filter: false });
		key(view, 'Backspace');
		expect(drawn(view)).toBe('See [shop](https://a.example|) now');
	});

	it('leaves a change that is not the reader\'s own alone', () => {
		const view = mount(`See ${LINK}`);
		view.dispatch({ changes: { from: LINK.indexOf('https') + 4, to: view.state.doc.length, insert: 'ttp://b.example)' } });
		expect(view.state.doc.toString()).toContain('b.example)');
	});
});
