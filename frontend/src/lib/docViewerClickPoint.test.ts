import { afterEach, describe, expect, it, vi } from 'vitest';
import { clickAnchor, createCommentOpeners } from './docViewerClickPoint';

const ownRects = Range.prototype.getClientRects;
afterEach(() => { document.body.replaceChildren(); vi.restoreAllMocks(); Range.prototype.getClientRects = ownRects; });

const press = (target: Element, init: MouseEventInit) => {
	const event = new MouseEvent('click', { bubbles: true, ...init });
	target.dispatchEvent(event);
	return event;
};

describe('clickAnchor', () => {
	it('has no point without a click, or for a button pressed from the keyboard', () => {
		const button = document.body.appendChild(document.createElement('button'));
		expect(clickAnchor(undefined, () => null)).toBeNull();
		expect(clickAnchor(press(button, { detail: 0, clientX: 5, clientY: 5 }), () => null)).toBeNull();
	});
	it('sits at the pointer, against a margin marker’s own box', () => {
		const marker = document.body.appendChild(document.createElement('button'));
		marker.className = 'cm-comment-marker';
		vi.spyOn(marker, 'getBoundingClientRect').mockReturnValue(new DOMRect(4, 100, 20, 18));
		const rect = clickAnchor(press(marker, { detail: 1, clientX: 12, clientY: 108 }), () => null)!()!;
		expect([rect.x, rect.top, rect.width, rect.height]).toEqual([12, 100, 0, 18]);
	});
	it('sits at the pointer, against the clicked line’s box', () => {
		const line = document.body.appendChild(document.createElement('div'));
		line.textContent = 'alpha beta gamma';
		line.style.lineHeight = '24px';
		// jsdom draws no text: give the paragraph two lines of boxes.
		Range.prototype.getClientRects = () => [new DOMRect(0, 200, 300, 20), new DOMRect(0, 224, 300, 20)] as unknown as DOMRectList;
		const rect = clickAnchor(press(line, { detail: 1, clientX: 90, clientY: 230 }), () => null)!()!;
		expect([rect.x, rect.top, rect.height]).toEqual([90, 222, 24]);
	});
	it('sits against the whole of a highlight up to three lines tall, and against the pressed line of a taller one', () => {
		const line = document.body.appendChild(document.createElement('div'));
		line.textContent = 'alpha beta gamma';
		line.style.lineHeight = '24px';
		Range.prototype.getClientRects = () => [new DOMRect(0, 200, 300, 20), new DOMRect(0, 224, 300, 20)] as unknown as DOMRectList;
		const short = clickAnchor(press(line, { detail: 1, clientX: 90, clientY: 205 }), () => new DOMRect(0, 200, 300, 44))!()!;
		expect([short.top, short.bottom]).toEqual([198, 244]);
		const tall = clickAnchor(press(line, { detail: 1, clientX: 90, clientY: 205 }), () => new DOMRect(0, 200, 300, 200))!()!;
		expect([tall.top, tall.height]).toEqual([198, 24]);
	});
	it('keeps clear of pressed suggested words, which have no text to measure, and of the whole row they make', () => {
		document.body.innerHTML = '<table><tbody><tr class="cm-suggestion-added"><td><span class="cm-suggestion-insert" data-insert="Order the new kiln shelves"></span></td></tr><tr><td>Tomas<span class="cm-suggestion-insert" data-insert=" and Dana"></span></td></tr></tbody></table>';
		const [row] = document.querySelectorAll('tr'), [words, inCell] = document.querySelectorAll<HTMLElement>('span');
		for (const span of [words, inCell]) span.style.lineHeight = '24px';
		// An empty element's own range has no boxes; the words it draws from its attribute do.
		Range.prototype.getClientRects = () => [] as unknown as DOMRectList;
		words.getClientRects = () => [new DOMRect(10, 208, 90, 20), new DOMRect(10, 232, 60, 20)] as unknown as DOMRectList;
		inCell.getClientRects = () => [new DOMRect(60, 268, 70, 20)] as unknown as DOMRectList;
		inCell.getBoundingClientRect = () => new DOMRect(60, 268, 70, 20);
		words.getBoundingClientRect = () => new DOMRect(10, 208, 90, 44);
		row.getBoundingClientRect = () => new DOMRect(0, 200, 300, 60);
		const table = () => new DOMRect(0, 100, 300, 400);
		const added = clickAnchor(press(words, { detail: 1, clientX: 40, clientY: 215 }), table)!()!;
		expect([added.x, added.top, added.bottom]).toEqual([40, 200, 260]);
		const within = clickAnchor(press(inCell, { detail: 1, clientX: 90, clientY: 275 }), table)!()!;
		expect([within.x, within.top, within.bottom]).toEqual([90, 266, 290]);
		// The row's padding and its empty cells open the card too, with no words under the pointer.
		const cell = row.cells[0];
		cell.style.lineHeight = '24px';
		const padding = clickAnchor(press(cell, { detail: 1, clientX: 200, clientY: 256 }), table)!()!;
		expect([padding.x, padding.top, padding.bottom]).toEqual([200, 200, 268]);
		// Three lines of words are kept whole, though the cell's padding makes the row taller than three lines.
		words.getBoundingClientRect = () => new DOMRect(10, 208, 90, 68);
		row.getBoundingClientRect = () => new DOMRect(0, 200, 300, 84);
		const three = clickAnchor(press(words, { detail: 1, clientX: 40, clientY: 215 }), table)!()!;
		expect([three.top, three.bottom]).toEqual([200, 284]);
		// A row too tall to keep whole: the pressed line of it.
		words.getBoundingClientRect = () => new DOMRect(10, 208, 90, 184);
		row.getBoundingClientRect = () => new DOMRect(0, 200, 300, 200);
		const tall = clickAnchor(press(words, { detail: 1, clientX: 40, clientY: 240 }), table)!()!;
		expect([tall.top, tall.bottom]).toEqual([230, 254]);
	});
	it('follows its comment’s text as it moves, and hides when the text’s box does', () => {
		const marker = document.body.appendChild(document.createElement('button'));
		marker.className = 'cm-comment-marker';
		vi.spyOn(marker, 'getBoundingClientRect').mockReturnValue(new DOMRect(4, 100, 20, 18));
		let text: DOMRect | null = new DOMRect(40, 100, 200, 18);
		const anchor = clickAnchor(press(marker, { detail: 1, clientX: 12, clientY: 108 }), () => text)!;
		text = new DOMRect(40, 60, 200, 18);
		const moved = anchor()!;
		expect([moved.x, moved.top, moved.height]).toEqual([12, 60, 18]);
		text = null;
		expect(anchor()).toBeNull();
	});
});

describe('createCommentOpeners', () => {
	const openers = () => {
		const ui = { focusComment: vi.fn(() => false), focusMarker: vi.fn() };
		const scroll = { stay: vi.fn(), toComment: vi.fn() };
		return { ui, open: createCommentOpeners(ui as never, scroll as never) };
	};
	it('reads the thread for a click or tap on its highlight, and not for a caret moved in by keys', () => {
		const { ui, open } = openers();
		open.comment('c', () => null);
		expect(ui.focusComment).toHaveBeenLastCalledWith('c', expect.anything(), undefined, false, false);
		Range.prototype.getClientRects = () => [] as unknown as DOMRectList;
		const span = document.body.appendChild(document.createElement('span'));
		// A phone tap has no point to open at, and still reads.
		open.comment('c', () => null, undefined, press(span, { detail: 1 }));
		expect(ui.focusComment).toHaveBeenLastCalledWith('c', expect.anything(), undefined, expect.any(Boolean), true);
	});
});
