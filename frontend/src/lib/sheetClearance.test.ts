import { describe, expect, it } from 'vitest';
import { capSheetAboveText, giveBackRoom, holdSheetHeight, keepTextClear, keptWhole, liftSheetCap, placeAboveSheet, SHEET_GAP, sheetCapped, sheetRaised } from './sheetClearance';

/**
 * A sheet in a drawer whose content is `natural` px tall: it lays out at that height, or at its cap when the cap is lower, its body
 * then showing only part of its content.
 */
function sheet(backdropBottom: number, natural = 600): HTMLElement {
	const backdrop = document.createElement('div');
	backdrop.setAttribute('data-adaptive-drawer', '');
	backdrop.getBoundingClientRect = () => ({ bottom: backdropBottom, top: 0, left: 0, right: 393, width: 393, height: backdropBottom, x: 0, y: 0, toJSON: () => ({}) });
	const panel = document.createElement('div');
	panel.getBoundingClientRect = () => {
		const cap = Number.parseFloat(panel.style.getPropertyValue('--drawer-text-cap'));
		const height = Number.isFinite(cap) ? Math.min(natural, cap) : natural;
		return { bottom: backdropBottom, top: backdropBottom - height, left: 0, right: 393, width: 393, height, x: 0, y: backdropBottom - height, toJSON: () => ({}) };
	};
	const body = document.createElement('div');
	body.className = 'drawer-body';
	Object.defineProperty(body, 'scrollHeight', { get: () => natural });
	Object.defineProperty(body, 'clientHeight', { get: () => panel.getBoundingClientRect().height });
	panel.append(body);
	backdrop.append(panel);
	document.body.append(backdrop);
	return panel;
}

describe('capSheetAboveText', () => {
	it('lets the sheet rise only as far as leaves the text and a gap each side above it', () => {
		const panel = sheet(852);
		capSheetAboveText(panel, { height: 46, regionTop: 122 });
		expect(panel.style.getPropertyValue('--drawer-text-cap')).toBe(`${852 - (122 + SHEET_GAP + 46 + SHEET_GAP)}px`);
	});

	it('never caps the sheet below a usable height', () => {
		const panel = sheet(568);
		capSheetAboveText(panel, { height: 400, regionTop: 100 });
		expect(panel.style.getPropertyValue('--drawer-text-cap')).toBe('200px');
	});

	it('gives the same cap however often it runs', () => {
		const panel = sheet(852);
		capSheetAboveText(panel, { height: 21, regionTop: 125 });
		const first = panel.style.getPropertyValue('--drawer-text-cap');
		capSheetAboveText(panel, { height: 21, regionTop: 125 });
		expect(panel.style.getPropertyValue('--drawer-text-cap')).toBe(first);
	});

	it('does nothing for a panel that is not in a drawer', () => {
		const panel = document.createElement('div');
		capSheetAboveText(panel, { height: 21, regionTop: 125 });
		expect(panel.style.getPropertyValue('--drawer-text-cap')).toBe('');
	});
});

describe('liftSheetCap', () => {
	it('only a capped sheet can be pulled up, and once it is, it reads as raised and no longer capped', () => {
		const panel = sheet(852);
		expect(sheetCapped(panel)).toBe(false);
		capSheetAboveText(panel, { height: 400, regionTop: 100 });
		expect(sheetCapped(panel)).toBe(true);
		expect(sheetRaised(panel)).toBe(false);
		liftSheetCap(panel);
		expect(panel.style.getPropertyValue('--drawer-text-cap')).toBe('');
		expect(sheetRaised(panel)).toBe(true);
		expect(sheetCapped(panel)).toBe(false);
	});

	it('a short thread under a tall cap is not held by it, so it cannot be pulled up, and the cap stays as it was', () => {
		const panel = sheet(852, 150);
		capSheetAboveText(panel, { height: 21, regionTop: 125 });
		const cap = panel.style.getPropertyValue('--drawer-text-cap');
		expect(Number.parseFloat(cap)).toBeGreaterThan(150);
		expect(sheetCapped(panel)).toBe(false);
		expect(panel.style.getPropertyValue('--drawer-text-cap')).toBe(cap);
		expect(sheetRaised(panel)).toBe(false);
	});

	it('a sheet exactly as tall as its cap is not held by it', () => {
		const panel = sheet(852, 300);
		panel.style.setProperty('--drawer-text-cap', '300px');
		expect(sheetCapped(panel)).toBe(false);
		panel.style.setProperty('--drawer-text-cap', '298px');
		expect(sheetCapped(panel)).toBe(true);
	});

	it('reads a capped sheet with long content as held, with transitions on, without touching the sheet: nothing can start a transition', () => {
		const panel = sheet(852, 900);
		panel.style.transition = 'max-height 220ms ease';
		capSheetAboveText(panel, { height: 46, regionTop: 122 });
		const events: string[] = [];
		for (const type of ['transitionrun', 'transitionstart', 'transitioncancel', 'transitionend']) panel.addEventListener(type, () => events.push(type));
		const writes: MutationRecord[] = [];
		const observer = new MutationObserver((records) => writes.push(...records));
		observer.observe(panel, { attributes: true, subtree: true });
		expect(sheetCapped(panel)).toBe(true);
		writes.push(...observer.takeRecords());
		observer.disconnect();
		expect(writes).toEqual([]);
		expect(events).toEqual([]);
	});

	it('a sheet the screen holds lower than its cap is not held by the cap, so lifting the cap would not grow it', () => {
		const panel = sheet(852, 900);
		panel.style.setProperty('--drawer-text-cap', '700px');
		panel.getBoundingClientRect = () => ({ bottom: 852, top: 252, left: 0, right: 393, width: 393, height: 600, x: 0, y: 252, toJSON: () => ({}) });
		expect(sheetCapped(panel)).toBe(false);
	});

	it('a new sheet starts capped again', () => {
		const first = sheet(852);
		capSheetAboveText(first, { height: 400, regionTop: 100 });
		liftSheetCap(first);
		const next = sheet(852);
		capSheetAboveText(next, { height: 400, regionTop: 100 });
		expect(sheetCapped(next)).toBe(true);
		expect(sheetRaised(null)).toBe(false);
	});
});

function scroller(scrollHeight: number, clientHeight: number, scrollTop: number): HTMLElement {
	const el = document.createElement('div');
	Object.defineProperty(el, 'scrollHeight', { value: scrollHeight });
	Object.defineProperty(el, 'clientHeight', { value: clientHeight });
	el.scrollTop = scrollTop;
	el.style.paddingBottom = '10px';
	document.body.append(el);
	return el;
}

// The space for text: from the band's top plus a gap to the sheet's top less a gap (here 116 to 464, 348 tall).
const band = { top: 100, sheetTop: 480 };

describe('placeAboveSheet', () => {
	it('centres text the sheet covers in the space above it', () => {
		const el = scroller(2000, 600, 300);
		placeAboveSheet(el, { top: 500, bottom: 521 }, band, true);
		// Centre of the space is 290; the text's centre is 510.5.
		expect(el.scrollTop).toBe(300 + 510.5 - 290);
	});

	it('leaves text that is already in the space where it is', () => {
		const el = scroller(2000, 600, 300);
		placeAboveSheet(el, { top: 200, bottom: 221 }, band, true);
		expect(el.scrollTop).toBe(300);
	});

	it('keeps a gap between the text and the sheet: text touching the sheet moves', () => {
		const el = scroller(2000, 600, 300);
		placeAboveSheet(el, { top: 450, bottom: 480 - SHEET_GAP + 1 }, band, true);
		expect(el.scrollTop).toBeGreaterThan(300);
	});

	it('after opening, lifts only text a movement has put under the sheet, never text the reader scrolled above it', () => {
		const el = scroller(2000, 600, 300);
		placeAboveSheet(el, { top: 20, bottom: 41 }, band, false);
		expect(el.scrollTop).toBe(300);
		placeAboveSheet(el, { top: 500, bottom: 521 }, band, false);
		expect(el.scrollTop).toBeGreaterThan(300);
	});

	it('shows text taller than the space from its first line', () => {
		const el = scroller(2000, 600, 300);
		placeAboveSheet(el, { top: 500, bottom: 1000 }, band, true);
		expect(el.scrollTop).toBe(300 + 500 - (band.top + SHEET_GAP));
	});

	it('adds only the room missing below the content, on top of the padding it has, and gives it back', () => {
		// 20 left below; the lift is 510.5 - 290 = 220.5, so 201 more (rounded up) on top of 10.
		const el = scroller(1000, 600, 380);
		placeAboveSheet(el, { top: 500, bottom: 521 }, band, true);
		expect(el.style.paddingBottom).toBe('211px');
		giveBackRoom(el);
		expect(el.style.paddingBottom).toBe('10px');
	});

	it('adds nothing when the content already has the room, and giving back changes nothing', () => {
		const el = scroller(2000, 600, 300);
		placeAboveSheet(el, { top: 500, bottom: 521 }, band, true);
		giveBackRoom(el);
		expect(el.style.paddingBottom).toBe('10px');
	});
});

describe('keepTextClear', () => {
	/** A sheet at the bottom of an 852 px page whose content can change height, over a page scrolled to 300 with `text` drawn at `top`. */
	function page(natural: number, top: number, bottom = 852) {
		let content = natural, edge = bottom;
		const panel = sheet(852, 0), backdrop = panel.parentElement!, el = scroller(4000, 800, 300);
		backdrop.getBoundingClientRect = () => ({ bottom: edge } as DOMRect);
		Object.defineProperty(panel, 'offsetHeight', { get: () => Math.min(content, Number.parseFloat(panel.style.getPropertyValue('--drawer-text-cap')) || Infinity) });
		return {
			panel, el,
			holds: (height: number) => { content = height; },
			endsAt: (at: number) => { edge = at; },
			sheetTop: () => edge - panel.offsetHeight,
			textBottom: () => top + 21 - (el.scrollTop - 300),
			after: (move: Parameters<typeof keepTextClear>[1], capped = true) => {
				const drawn = top - (el.scrollTop - 300);
				return keepTextClear(panel, move, el, { top: drawn, bottom: drawn + 21 }, 100, capped);
			},
		};
	}

	it('never moves the page for what the sheet holds: the sheet grows as far as the text and no further', () => {
		const at = page(300, 400);
		expect(at.after({ cause: 'open' })).toBe(0);
		at.holds(700);
		expect(at.after({ cause: 'content' })).toBe(0);
		expect(at.el.scrollTop).toBe(300);
		expect(at.sheetTop()).toBe(421 + SHEET_GAP);
	});

	it('lets the sheet take the room a falling keyboard gives, below the text, without moving the page', () => {
		const at = page(600, 200, 500);
		at.after({ cause: 'open' });
		const placed = at.el.scrollTop;
		at.endsAt(852);
		expect(at.after({ cause: 'content' })).toBe(0);
		expect(at.el.scrollTop).toBe(placed);
		expect(at.sheetTop()).toBeGreaterThanOrEqual(at.textBottom() + SHEET_GAP);
	});

	it('lifts the text for the reader’s own writing once the sheet needs its room', () => {
		const at = page(415, 400);
		at.after({ cause: 'open' });
		expect(at.sheetTop()).toBe(437);
		at.holds(500);
		expect(at.after({ cause: 'write', grew: 60 })).toBeGreaterThan(0);
		expect(at.textBottom()).toBeLessThanOrEqual(at.sheetTop() - SHEET_GAP);
	});

	it('lifts the text for a keyboard that rises under the sheet', () => {
		const at = page(300, 400);
		at.after({ cause: 'open' });
		at.endsAt(500);
		expect(at.after({ cause: 'rise' })).toBeGreaterThan(0);
		expect(at.textBottom()).toBeLessThanOrEqual(at.sheetTop() - SHEET_GAP);
	});

	it('makes room by shortening the sheet when the page shifts, and lifts the text only when that is not enough', () => {
		const at = page(400, 330);
		at.after({ cause: 'open' });
		at.endsAt(752);
		expect(at.after({ cause: 'shift' })).toBe(0);
		expect(at.sheetTop()).toBe(351 + SHEET_GAP);
		at.endsAt(500);
		expect(at.after({ cause: 'shift' })).toBeGreaterThan(0);
	});

	it('leaves text the reader scrolled under the sheet there, and the sheet as it is', () => {
		const at = page(300, 400);
		at.after({ cause: 'open' });
		const cap = at.panel.style.getPropertyValue('--drawer-text-cap');
		at.el.scrollTop = 0;
		expect(at.after({ cause: 'content' })).toBe(0);
		expect(at.el.scrollTop).toBe(0);
		expect(at.panel.style.getPropertyValue('--drawer-text-cap')).toBe(cap);
	});

	it('gives a sheet that is not capped no cap', () => {
		const at = page(300, 700);
		expect(at.after({ cause: 'open' }, false)).toBeGreaterThan(0);
		at.after({ cause: 'content' }, false);
		expect(at.panel.style.getPropertyValue('--drawer-text-cap')).toBe('');
	});

	it('does nothing for a sheet the reader pulled up', () => {
		const at = page(300, 700);
		liftSheetCap(at.panel);
		expect(at.after({ cause: 'rise' })).toBe(0);
		expect(at.panel.style.getPropertyValue('--drawer-text-cap')).toBe('');
	});
});

describe('holdSheetHeight', () => {
	const frames = () => new Promise<void>((done) => requestAnimationFrame(() => requestAnimationFrame(() => done())));

	it('caps the sheet at the height it has, and a later cap from the room above never lets it grow past that', () => {
		const panel = sheet(852, 443);
		capSheetAboveText(panel, { height: 46, regionTop: 122 });
		expect(panel.style.getPropertyValue('--drawer-text-cap')).toBe('652px');
		holdSheetHeight(panel);
		expect(panel.style.getPropertyValue('--drawer-text-cap')).toBe('443px');
		capSheetAboveText(panel, { height: 46, regionTop: 122 });
		expect(panel.style.getPropertyValue('--drawer-text-cap')).toBe('443px');
		// A cap that leaves less room than the held height still wins.
		capSheetAboveText(panel, { height: 300, regionTop: 122 });
		expect(panel.style.getPropertyValue('--drawer-text-cap')).toBe('398px');
	});

	it('turns the height transition off for the press, so the sheet does not swell towards its cap and settle back, then gives it back', async () => {
		const panel = sheet(852, 443);
		capSheetAboveText(panel, { height: 46, regionTop: 122 });
		holdSheetHeight(panel);
		expect(panel.style.transition).toBe('none');
		await frames();
		expect(panel.style.transition).toBe('');
	});

	it('takes the pulled grabber out of the height it holds', () => {
		const panel = sheet(852, 443);
		capSheetAboveText(panel, { height: 46, regionTop: 122 });
		panel.style.setProperty('--drawer-pull', '40px');
		holdSheetHeight(panel);
		expect(panel.style.getPropertyValue('--drawer-text-cap')).toBe('403px');
	});

	it('is the cap the grabber lifts: the held sheet grows when pulled up, and nothing holds it after', () => {
		const panel = sheet(852, 600);
		capSheetAboveText(panel, { height: 46, regionTop: 122 });
		holdSheetHeight(panel);
		expect(panel.style.getPropertyValue('--drawer-text-cap')).toBe('600px');
		const held = sheet(852, 443);
		capSheetAboveText(held, { height: 46, regionTop: 122 });
		holdSheetHeight(held);
		expect(sheetCapped(held)).toBe(false); // nothing more to show: the body fits
		liftSheetCap(held);
		expect(held.style.getPropertyValue('--drawer-text-cap')).toBe('');
		capSheetAboveText(held, { height: 46, regionTop: 122 });
		expect(held.style.getPropertyValue('--drawer-text-cap')).toBe('652px');
	});

	it('leaves a sheet with no cap, and a sheet the reader pulled up, as they are', () => {
		const bare = sheet(852, 443);
		holdSheetHeight(bare);
		expect(bare.style.getPropertyValue('--drawer-text-cap')).toBe('');
		expect(bare.style.transition).toBe('');
		const raisedPanel = sheet(852, 443);
		capSheetAboveText(raisedPanel, { height: 46, regionTop: 122 });
		liftSheetCap(raisedPanel);
		holdSheetHeight(raisedPanel);
		expect(raisedPanel.style.getPropertyValue('--drawer-text-cap')).toBe('');
		holdSheetHeight(null);
	});
});

describe('keptWhole', () => {
	it('keeps a highlight of up to three lines whole and only the pressed line of a taller one', () => {
		expect(keptWhole(21, 21)).toBe(true);
		expect(keptWhole(63, 21)).toBe(true);
		expect(keptWhole(64, 21)).toBe(false);
	});
});
