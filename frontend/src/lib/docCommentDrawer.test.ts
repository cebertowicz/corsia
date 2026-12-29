import { afterEach, describe, expect, it, vi } from 'vitest';
import { clickedOpener, listAnchorRect, onSheetMoved, openerFocus, presence, scrollListToCard, writingField } from './docCommentDrawer';
import { TRANSCRIPT_MOVED } from './sheetClearance';

afterEach(() => { document.body.replaceChildren(); vi.unstubAllGlobals(); });

describe('listAnchorRect', () => {
	it.each(['header', 'div'])('uses the marked %s row bottom and the entry width', (tag) => {
		document.body.innerHTML = `<${tag} data-document-bar-row><span><button></button></span></${tag}>`;
		const row = document.querySelector<HTMLElement>('[data-document-bar-row]')!;
		const entry = row.querySelector('button')!;
		row.getBoundingClientRect = () => new DOMRect(0, 0, 300, 60);
		entry.getBoundingClientRect = () => new DOMRect(90, 12, 58, 36);
		const anchor = listAnchorRect(entry)!;
		expect([anchor.left, anchor.right, anchor.top, anchor.bottom]).toEqual([90, 148, 12, 60]);
	});
	it('retains an entry outside a marked row and handles a missing entry', () => {
		const entry = document.createElement('button');
		entry.getBoundingClientRect = () => new DOMRect(90, 12, 58, 36);
		expect(listAnchorRect(entry)?.bottom).toBe(48);
		expect(listAnchorRect(null)).toBeNull();
	});
});

it('keeps a visible candidate in place while still scrolling ordinary or offscreen cards', () => {
	document.body.innerHTML = '<section><div class="drawer-comments"><div><div data-comment-id="a"></div></div></div></section>';
	const drawer = document.querySelector<HTMLElement>('section')!;
	const list = drawer.querySelector<HTMLElement>('.drawer-comments')!;
	const card = drawer.querySelector<HTMLElement>('[data-comment-id]')!;
	list.getBoundingClientRect = () => ({ top: 100, bottom: 500 } as DOMRect);
	card.getBoundingClientRect = () => ({ top: 200, bottom: 300 } as DOMRect);
	list.scrollTo = vi.fn();
	scrollListToCard(drawer, 'a', false, true);
	expect(list.scrollTo).not.toHaveBeenCalled();
	scrollListToCard(drawer, 'a', true, true);
	expect(list.scrollTo).toHaveBeenCalledTimes(1);
	card.getBoundingClientRect = () => ({ top: 600, bottom: 700 } as DOMRect);
	scrollListToCard(drawer, 'a', false, true);
	expect(list.scrollTo).toHaveBeenCalledTimes(2);
	card.getBoundingClientRect = () => ({ top: 200, bottom: 300 } as DOMRect);
	scrollListToCard(drawer, 'a', false);
	expect(list.scrollTo).toHaveBeenCalledTimes(3);
});

describe('openerFocus', () => {
	function list() {
		document.body.innerHTML = '<div data-comment-id="c1"><div class="ct"><button type="button" class="ct-num">1</button><p>text</p><button type="button">Resolve</button></div></div><button type="button" data-region-thumb>thumb</button>';
		return {
			card: document.querySelector<HTMLElement>('[data-comment-id]')!,
			number: document.querySelector<HTMLElement>('.ct-num')!,
			resolve: document.querySelectorAll<HTMLElement>('button')[1],
			thumb: document.querySelector<HTMLElement>('[data-region-thumb]')!,
		};
	}

	it('finds the card or thumbnail a click landed on', () => {
		const { card, thumb } = list();
		const click = (target: Element) => { const event = new MouseEvent('click', { bubbles: true }); target.dispatchEvent(event); return event; };
		let seen: Element | null = null;
		document.addEventListener('click', (event) => { seen = clickedOpener(event); }, { once: true });
		click(card.querySelector('p')!);
		expect(seen).toBe(card);
		document.addEventListener('click', (event) => { seen = clickedOpener(event); }, { once: true });
		click(thumb);
		expect(seen).toBe(thumb);
		document.addEventListener('click', (event) => { seen = clickedOpener(event); }, { once: true });
		click(document.body);
		expect(seen).toBeNull();
	});

	it('returns to what had focus inside the opener, else its own first control', () => {
		const { card, number, resolve, thumb } = list();
		expect(openerFocus(card, resolve)).toBe(resolve);
		// A click on a card's text focuses nothing: its number, which shows it on the image, takes focus back.
		expect(openerFocus(card, document.body)).toBe(number);
		expect(openerFocus(thumb, thumb)).toBe(thumb);
		expect(openerFocus(thumb, document.body)).toBe(thumb);
	});

	it('has nowhere to return to once the opener has gone', () => {
		const { card } = list();
		card.remove();
		expect(openerFocus(card, null)).toBeNull();
		expect(openerFocus(null, null)).toBeNull();
	});
});

describe('presence', () => {
	it('reports shown when the first element mounts and gone only once the last has left', () => {
		const reports: boolean[] = [];
		const shown = presence((value) => reports.push(value));
		const sheet = shown(document.createElement('section'));
		expect(reports).toEqual([true]);
		// The drawer changes form: the new one mounts before the old one's outro ends, and nothing is reported.
		const beside = shown(document.createElement('section'));
		sheet.destroy();
		expect(reports).toEqual([true]);
		beside.destroy();
		expect(reports).toEqual([true, false]);
	});
});

describe('onSheetMoved', () => {
	const frame = () => new Promise((resolve) => requestAnimationFrame(resolve));
	/** A watched sheet, already placed, whose reply field is on screen above a keyboard: 500 px of the page are visible. */
	async function watched() {
		const viewport = Object.assign(new EventTarget(), { height: 500, offsetTop: 0 });
		vi.stubGlobal('visualViewport', viewport);
		let resized = () => {};
		const observed = new Set<Element>();
		vi.stubGlobal('ResizeObserver', class { constructor(seen: () => void) { resized = seen; } observe(el: Element) { observed.add(el); } unobserve(el: Element) { observed.delete(el); } disconnect() { observed.clear(); } });
		const panel = document.createElement('div'), reveal = vi.fn();
		let sheetTall = 300;
		Object.defineProperty(panel, 'offsetHeight', { get: () => sheetTall });
		const addField = (height: number) => {
			const field = document.createElement('textarea');
			let tall = height;
			Object.defineProperty(field, 'offsetHeight', { get: () => tall });
			panel.append(field);
			return { field, tallness: (now: number) => { tall = now; } };
		};
		const { field, tallness } = addField(40);
		const stop = onSheetMoved(panel, reveal);
		const settle = async () => { await frame(); await frame(); };
		await settle();
		const said = () => { const moves = reveal.mock.calls.map(([move]) => move); reveal.mockClear(); return moves; };
		return {
			panel, field, observed, said, stop, viewport, addField, settle,
			/** The sheet changes size for something it holds. */
			resize: async () => { resized(); await settle(); },
			holds: (tall: number) => { sheetTall = tall; },
			write: async (tall: number) => { tallness(tall); resized(); await settle(); },
			visible: async (height: number, offsetTop = 0) => { const event = height === viewport.height ? 'scroll' : 'resize'; Object.assign(viewport, { height, offsetTop }); viewport.dispatchEvent(new Event(event)); await settle(); },
			transcriptMoves: async () => { document.dispatchEvent(new Event(TRANSCRIPT_MOVED)); await settle(); },
		};
	}

	it('says a sheet opened, once, in the frame after it is up', async () => {
		const sheet = await watched();
		expect(sheet.said()).toEqual([{ cause: 'open' }]);
		sheet.stop();
	});

	it('says only what the sheet holds changed when a reply lands, however it was sent, and when the field empties', async () => {
		const sheet = await watched();
		await sheet.write(200);
		sheet.said();
		await sheet.write(40);
		await sheet.resize();
		expect(sheet.said()).toEqual([{ cause: 'content' }, { cause: 'content' }]);
		sheet.stop();
	});

	it('says how much the reader wrote when the field grows, also inside a sheet that keeps its size', async () => {
		const sheet = await watched();
		sheet.said();
		expect(sheet.observed.has(sheet.field)).toBe(true);
		await sheet.write(61);
		expect(sheet.said()).toEqual([{ cause: 'write', grew: 21, from: 300 }]);
		sheet.stop();
	});

	it('says how tall the sheet was before the writing, though a reply made it taller in the same frame', async () => {
		const sheet = await watched();
		sheet.said();
		sheet.holds(415);
		await sheet.write(61);
		await sheet.write(82);
		expect(sheet.said()).toEqual([{ cause: 'write', grew: 21, from: 300 }, { cause: 'write', grew: 21, from: 415 }]);
		sheet.stop();
	});

	it('takes the agents to tag opening in the box for the reader writing, and their closing for content', async () => {
		const sheet = await watched();
		const box = document.createElement('div'), tags = document.createElement('div');
		box.dataset.replyComposer = '';
		sheet.panel.append(box);
		box.append(sheet.field);
		await sheet.resize();
		sheet.said();
		expect(sheet.observed.has(box)).toBe(true);
		tags.className = 'mention-region';
		Object.defineProperty(tags, 'offsetHeight', { value: 120 });
		box.prepend(tags);
		await sheet.resize();
		tags.remove();
		await sheet.resize();
		expect(sheet.said()).toEqual([{ cause: 'write', grew: 120, from: 300 }, { cause: 'content' }]);
		sheet.stop();
	});

	it('does not take a field that replaces another for writing', async () => {
		const sheet = await watched();
		sheet.said();
		sheet.field.remove();
		const next = sheet.addField(120);
		await sheet.resize();
		expect(sheet.said()).toEqual([{ cause: 'content' }]);
		expect([...sheet.observed]).toEqual([sheet.panel, next.field]);
		sheet.stop();
	});

	it('tells the keyboard rising from its falling, whatever way the page slides as it falls', async () => {
		const sheet = await watched();
		await sheet.visible(400, 200);
		sheet.said();
		await sheet.visible(852, 0);
		expect(sheet.said()).toEqual([{ cause: 'content' }]);
		await sheet.visible(500, 100);
		expect(sheet.said()).toEqual([{ cause: 'rise' }]);
		sheet.stop();
	});

	it('says the page shifted when the visible area slides at the same height, or the keyboard moved the transcript', async () => {
		const sheet = await watched();
		sheet.said();
		await sheet.visible(500, 120);
		await sheet.transcriptMoves();
		expect(sheet.said()).toEqual([{ cause: 'shift' }, { cause: 'shift' }]);
		sheet.stop();
	});

	it('says nothing more once stopped, and opens anew for the next comment in the same sheet', async () => {
		const sheet = await watched();
		sheet.said();
		sheet.stop();
		await sheet.visible(400);
		expect(sheet.said()).toEqual([]);
		const next = vi.fn(), stop = onSheetMoved(sheet.panel, next);
		await sheet.settle();
		expect(next.mock.calls).toEqual([[{ cause: 'open' }]]);
		stop();
	});

	it('watches nothing without a sheet or something to call', async () => {
		const reveal = vi.fn();
		expect(() => onSheetMoved(null, reveal)()).not.toThrow();
		expect(() => onSheetMoved(document.createElement('div'))()).not.toThrow();
		await new Promise((resolve) => requestAnimationFrame(resolve));
		expect(reveal).not.toHaveBeenCalled();
	});
});

describe('writingField', () => {
	const surface = () => {
		document.body.innerHTML = '<div data-thread-id="a"><textarea class="ct-input"></textarea><button>Resolve</button></div>'
			+ '<div data-thread-id="gone"><textarea class="ct-input"></textarea></div><div class="composer"><textarea></textarea></div><textarea id="other"></textarea>';
		return (selector: string) => document.querySelector(selector);
	};

	it('names a reply field by its thread, so the other form finds the same one', () => {
		const at = surface();
		expect(writingField(at('[data-thread-id="a"] textarea'), [{ id: 'a' }], false)?.selector).toBe('[data-thread-id="a"] .ct-input');
	});

	it('names the composer only while a draft is the surface', () => {
		const at = surface();
		expect(writingField(at('.composer textarea'), [], true)?.selector).toBe('.composer textarea');
		expect(writingField(at('.composer textarea'), [], false)).toBeNull();
	});

	it('is null for anything that is not one of these comments\' fields', () => {
		const at = surface();
		expect(writingField(at('button'), [{ id: 'a' }], true)).toBeNull();
		expect(writingField(at('#other'), [{ id: 'a' }], true)).toBeNull();
		expect(writingField(at('[data-thread-id="gone"] textarea'), [{ id: 'a' }], true)).toBeNull();
		expect(writingField(null, [{ id: 'a' }], true)).toBeNull();
	});
});
