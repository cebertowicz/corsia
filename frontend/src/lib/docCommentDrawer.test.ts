import { afterEach, describe, expect, it, vi } from 'vitest';
import { clickedOpener, listAnchorRect, onSheetMoved, openerFocus, presence, scrollListToCard, writingField } from './docCommentDrawer';
import { sentFromSheet, TRANSCRIPT_MOVED } from './sheetClearance';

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
	it('asks to open once the sheet is up, then to move when it resizes or the visual viewport moves, one frame later', async () => {
		const viewport = new EventTarget();
		vi.stubGlobal('visualViewport', viewport);
		const panel = document.createElement('div'), reveal = vi.fn();
		const frame = () => new Promise((resolve) => requestAnimationFrame(resolve));
		const stop = onSheetMoved(panel, reveal);
		await frame(); await frame();
		expect(reveal.mock.calls).toEqual([[true]]);
		viewport.dispatchEvent(new Event('resize'));
		await frame(); await frame();
		viewport.dispatchEvent(new Event('scroll'));
		await frame(); await frame();
		expect(reveal.mock.calls).toEqual([[true], [false], [false]]);
		stop();
		viewport.dispatchEvent(new Event('resize'));
		await frame(); await frame();
		expect(reveal).toHaveBeenCalledTimes(3);
	});

	describe('after a reply is sent from the sheet', () => {
		const frame = () => new Promise((resolve) => requestAnimationFrame(resolve));
		/** A watched sheet, already placed, whose reply field is on screen above a keyboard. `sizeTo` is the visible height; `grow`, the sheet changing size. */
		async function watched() {
			const viewport = Object.assign(new EventTarget(), { height: 500 });
			vi.stubGlobal('visualViewport', viewport);
			let grown = () => {};
			vi.stubGlobal('ResizeObserver', class { constructor(seen: () => void) { grown = seen; } observe() {} disconnect() {} });
			const panel = document.createElement('div'), field = document.createElement('textarea'), reveal = vi.fn();
			panel.append(field);
			const stop = onSheetMoved(panel, reveal);
			await frame(); await frame();
			reveal.mockClear();
			const settle = async () => { await frame(); await frame(); };
			return {
				panel, reveal, stop,
				grow: async () => { grown(); await settle(); },
				sizeTo: async (height: number) => { viewport.height = height; viewport.dispatchEvent(new Event('resize')); await settle(); },
				transcriptMoves: async () => { document.dispatchEvent(new Event(TRANSCRIPT_MOVED)); await settle(); },
				write: () => field.dispatchEvent(new Event('input', { bubbles: true })),
				settled: async () => { for (let i = 0; i < 5; i += 1) await frame(); },
			};
		}

		it('leaves the page still while the sheet changes size and the keyboard falls, until the reader writes again', async () => {
			const sheet = await watched(), answered = sentFromSheet(sheet.panel);
			await sheet.grow();
			answered();
			await sheet.sizeTo(800);
			await sheet.transcriptMoves();
			await sheet.settled();
			await sheet.grow();
			expect(sheet.reveal).not.toHaveBeenCalled();
			sheet.write();
			await sheet.grow();
			expect(sheet.reveal.mock.calls).toEqual([[false]]);
			sheet.stop();
		});

		it('leaves the page still when the reply lands while the next one is being typed', async () => {
			const sheet = await watched(), answered = sentFromSheet(sheet.panel);
			sheet.write();
			answered();
			sheet.write();
			await sheet.grow();
			expect(sheet.reveal).not.toHaveBeenCalled();
			sheet.stop();
		});

		it('leaves the page still for what is typed while the sheet is still changing size with the answer', async () => {
			const sheet = await watched();
			let height = 700;
			sheet.panel.getBoundingClientRect = () => ({ height } as DOMRect);
			sentFromSheet(sheet.panel)();
			for (let i = 0; i < 12; i += 1) { height -= 10; await frame(); }
			sheet.write();
			await sheet.grow();
			expect(sheet.reveal).not.toHaveBeenCalled();
			await sheet.settled();
			sheet.write();
			await sheet.grow();
			expect(sheet.reveal.mock.calls).toEqual([[false]]);
			sheet.stop();
		});

		it('keeps the text in view when the keyboard comes up again before anything is written', async () => {
			const sheet = await watched(), answered = sentFromSheet(sheet.panel);
			answered();
			await sheet.sizeTo(800);
			await sheet.settled();
			expect(sheet.reveal).not.toHaveBeenCalled();
			await sheet.sizeTo(500);
			await sheet.transcriptMoves();
			expect(sheet.reveal.mock.calls).toEqual([[false], [false]]);
			sheet.stop();
		});

		it('keeps the text in view for a keyboard that comes up while the reply is on its way, and stays still as it lands', async () => {
			const sheet = await watched(), answered = sentFromSheet(sheet.panel);
			await sheet.sizeTo(800);
			await sheet.sizeTo(500);
			expect(sheet.reveal.mock.calls).toEqual([[false]]);
			answered();
			await sheet.grow();
			expect(sheet.reveal).toHaveBeenCalledOnce();
			sheet.stop();
		});

		it('does not let an earlier reply end a later one', async () => {
			const sheet = await watched();
			sentFromSheet(sheet.panel)();
			await sheet.settled();
			sentFromSheet(sheet.panel);
			sheet.write();
			await sheet.grow();
			expect(sheet.reveal).not.toHaveBeenCalled();
			sheet.stop();
		});

		it('still places another comment opened in the same sheet', async () => {
			const sheet = await watched();
			sentFromSheet(sheet.panel);
			sheet.stop();
			const next = onSheetMoved(sheet.panel, sheet.reveal);
			await frame(); await frame();
			expect(sheet.reveal.mock.calls).toEqual([[true]]);
			next();
		});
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
