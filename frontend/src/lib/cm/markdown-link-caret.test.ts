import { afterEach, describe, expect, it, vi } from 'vitest';
import { defaultKeymap, history, undo } from '@codemirror/commands';
import { markdown } from '@codemirror/lang-markdown';
import { forceParsing } from '@codemirror/language';
import { Annotation, EditorSelection, EditorState, type Extension } from '@codemirror/state';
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

describe('a delete that leaves nothing of a link on screen', () => {
	const selected = (part: string) => (view: EditorView) => { const at = view.state.doc.toString().indexOf(part); press(view, at, at + part.length); key(view, 'Backspace'); };
	const times = (count: number, name: string, init: KeyboardEventInit = {}) => (view: EditorView) => { for (let n = 0; n < count; n++) key(view, name, init); };

	it.each<[string, string, (view: EditorView) => void, string]>([
		['Backspace to the start of its name', `See ${LINK}| now`, times(4, 'Backspace'), 'See | now'],
		['Backspace when it is alone on its line', `${LINK}|`, times(4, 'Backspace'), '|'],
		['Backspace once more, which takes the space before it', `See ${LINK}| now`, times(5, 'Backspace'), 'See| now'],
		['Delete from before it', `See |${LINK} now`, times(4, 'Delete'), 'See | now'],
		['a word delete on a one-word name', `See ${LINK}| now`, times(1, 'Backspace', { ctrlKey: true }), 'See | now'],
		['its name selected and deleted', `See ${LINK} now`, (view) => { press(view, 'See ['.length, 'See [shop'.length); key(view, 'Backspace'); }, 'See | now'],
		['its title, then its name', 'See [shop](b.md "Our")| now', times(7, 'Backspace'), 'See | now'],
		['its name, then its title', 'See |[shop](b.md "Our") now', times(7, 'Delete'), 'See | now'],
		['a picture shown as a link', 'See ![tree](https://a.b)| now', times(4, 'Backspace'), 'See | now'],
		['a phone delete, which sends no key', `See [s|](https://a.example/b) now`, (view) => view.dispatch({ changes: { from: 'See ['.length, to: 'See [s'.length }, userEvent: 'input.type' }), 'See | now'],
		['all it draws, beside a picture with no description', 'See [![](https://a.b)x](b.md) now', selected('x'), 'See | now'],
		['all it draws, beside such a picture in italics', 'See [x *![](https://a.b)*](b.md) now', selected('x'), 'See | now'],
		['the last letter beside such a picture', 'See [![](https://a.b)x|](b.md) now', times(1, 'Backspace'), 'See | now'],
		['the letter that kept the marks around such a picture drawn', 'See [*![](https://a.b)*x](b.md) now', selected('x'), 'See | now'],
		['that letter, with a delete key', 'See [*![](https://a.b)*x|](b.md) now', times(1, 'Backspace'), 'See | now'],
		['all but a space', 'See [x ](b.md) now', selected('x'), 'See | now'],
		['a name in italics, its marks left out of the selection', 'See [*shop*](b.md) now', selected('shop'), 'See | now'],
		['a name in bold code', 'See [**`shop`**](b.md) now', selected('shop'), 'See | now'],
		['an escaped name', 'See [\\*](b.md) now', selected('*'), 'See | now'],
	])('takes the whole link: %s', (_name, marked, erase, left) => {
		const view = mount(marked);
		erase(view);
		expect(drawn(view)).toBe(left);
		type(view, 'new');
		expect(drawn(view), 'what is typed next is not linked').toBe(left.replace('|', 'new|'));
	});

	it('keeps the address while any of the name or title is still drawn', () => {
		for (const [text, part, left] of [
			['See [*x* y](b.md) now', 'x', 'See [** y](b.md) now'],
			['See [![tree](https://a.b)x](b.md) now', 'x', 'See [![tree](https://a.b)](b.md) now'],
			['See [*x*](b.md "Our") now', 'x', 'See [**](b.md "Our") now'],
		]) {
			const view = mount(text);
			selected(part)(view);
			expect(view.state.doc.toString()).toBe(left);
		}
	});

	it.each([
		['an empty link after it', 'See [x](a.md)[](b.md) now', 'x', 'See [](b.md) now'],
		['two empty links after it', 'See [x](a.md)[](b.md)[](c.md) now', 'x', 'See [](b.md)[](c.md) now'],
		['an empty link before it', 'See [](b.md)[x](a.md) now', 'x', 'See [](b.md) now'],
		['a picture with no description after it', 'See [x](a.md)![](https://a.b) now', 'x', 'See ![](https://a.b) now'],
		['marks that hide once the letter goes, then an empty link', 'See [*![](https://a.b)*x](a.md)[](b.md) now', 'x', 'See [](b.md) now'],
		['a drawn link after it', 'See [x](a.md)[y](b.md) now', 'x', 'See [y](b.md) now'],
		['plain text before an empty link', 'See x[](b.md) now', 'x', 'See [](b.md) now'],
		['part of each of two names', 'See [x](a.md)[yz](b.md) now', 'x](a.md)[y', 'See [z](b.md) now'],
		['both names', 'See [x](a.md)[y](b.md) now', 'x](a.md)[y', 'See  now'],
	])('leaves a link the delete never reached: %s', (_name, text, part, left) => {
		const view = mount(text), from = text.indexOf(part);
		view.dispatch({ changes: { from, to: from + part.length }, userEvent: 'delete.selection' });
		expect(view.state.doc.toString()).toBe(left);
	});

	it.each<[string, string, (view: EditorView) => void]>([
		['the tick selected', 'See [`![](https://a.b)`](b.md) now', selected('`')],
		['Delete from before the link', 'See |[`![](https://a.b)`](b.md) now', times(1, 'Delete')],
	])('keeps a link named only in code when one tick is deleted and the other then shows, and takes it with the second: %s', (_name, marked, erase) => {
		const view = mount(marked);
		erase(view);
		expect(view.state.doc.toString()).toBe('See [![](https://a.b)`](b.md) now');
		selected('`')(view);
		expect(view.state.doc.toString()).toBe('See  now');
	});

	it('keeps a link when deleting a code tick turns its words into a picture with nothing to draw', () => {
		const view = mount('See [x`![](https://a.b)`](b.md) now');
		selected('`')(view);
		expect(view.state.doc.toString()).toBe('See [x![](https://a.b)`](b.md) now');
	});

	it('keeps what was read as code when its mark is deleted, though it is then a picture with nothing to draw', () => {
		const view = mount('See x`![](https://a.b)` now');
		selected('`')(view);
		expect(view.state.doc.toString()).toBe('See x![](https://a.b)` now');
	});

	it.each([[LINK, 'shop'], ['[*![](https://a.b)*x](b.md)', 'x'], ['[![](https://a.b)![](https://a.b)~~x~~](b.md)', 'x']])('comes back whole on one undo: %s', (link, name) => {
		const view = mount(`See ${link} now`, history());
		selected(name)(view);
		expect(view.state.doc.toString()).toBe('See  now');
		undo(view);
		expect(view.state.doc.toString()).toBe(`See ${link} now`);
	});

	it('takes a link that was already empty, from either side or from inside it', () => {
		for (const [marked, name, left] of [
			['[](b.md)|', 'Backspace', '|'],
			['See [](b.md)| now', 'Backspace', 'See | now'],
			['See [|](b.md) now', 'Backspace', 'See | now'],
			['See [|](b.md) now', 'Delete', 'See | now'],
			['See |[](b.md) now', 'Delete', 'See | now'],
			['See [](b.md "")| now', 'Backspace', 'See | now'],
		] as const) {
			const view = mount(marked);
			key(view, name);
			expect(drawn(view), `${name} in ${marked}`).toBe(left);
		}
	});

	it('leaves an empty link alone when the text beside it is deleted', () => {
		const view = mount('See [](b.md) now');
		view.dispatch({ changes: { from: 3, to: 4 }, userEvent: 'delete.backward' });
		expect(view.state.doc.toString()).toBe('See[](b.md) now');
		view.dispatch({ changes: { from: 'See[](b.md)'.length, to: 'See[](b.md) '.length }, userEvent: 'delete.forward' });
		expect(view.state.doc.toString()).toBe('See[](b.md)now');
	});

	it('keeps the address while its name is typed over or a word in it is composed', () => {
		const formatted = mount('See [*shop*](b.md) now');
		press(formatted, 'See [*'.length, 'See [*shop'.length);
		type(formatted, 'new');
		expect(drawn(formatted)).toBe('See [*new|*](b.md) now');
		const over = mount(`See ${LINK} now`);
		press(over, 'See ['.length, 'See [shop'.length);
		type(over, 'new');
		expect(drawn(over)).toBe('See [new|](https://a.example/b) now');
		const composed = mount('See [s|](https://a.example/b) now'), at = 'See ['.length;
		composed.dispatch({ changes: { from: at, to: at + 1 }, selection: { anchor: at }, userEvent: 'input.type.compose' });
		composed.dispatch({ changes: { from: at, insert: 'ne' }, selection: { anchor: at + 2 }, userEvent: 'input.type.compose' });
		expect(drawn(composed)).toBe('See [ne|](https://a.example/b) now');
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
	it('that replaces text away from any address is passed on as it came, with its own caret and notes', () => {
		const note = Annotation.define<string>(), seen: Array<string | undefined> = [];
		const view = mount(`See ${LINK} now and then`, EditorView.updateListener.of((update) => { for (const tr of update.transactions) seen.push(tr.annotation(note)); }));
		const from = view.state.doc.toString().indexOf('now');
		view.dispatch({ changes: { from, to: from + 3, insert: 'later' }, selection: { anchor: from + 2 }, annotations: note.of('mine'), userEvent: 'input.type' });
		expect(drawn(view)).toBe(`See ${LINK} la|ter and then`);
		expect(seen.at(-1)).toBe('mine');
	});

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
