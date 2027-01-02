import { describe, expect, it } from 'vitest';
import { keepTextClear, liftSheetCap, SHEET_GAP } from './sheetClearance';
import { scroller, sheet } from './sheetClearanceFixtures';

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
		expect(at.after({ cause: 'write', grew: 60, from: 415 })).toBeGreaterThan(0);
		expect(at.textBottom()).toBeLessThanOrEqual(at.sheetTop() - SHEET_GAP);
	});

	it('does not take a reply that lands as the draft wraps for writing: the page moves only if the writing alone needs it', () => {
		const alone = page(300, 400), withReply = page(300, 400);
		for (const at of [alone, withReply]) at.after({ cause: 'open' });
		alone.holds(320);
		withReply.holds(700);
		for (const at of [alone, withReply]) expect(at.after({ cause: 'write', grew: 20, from: 300 })).toBe(0);
		expect(withReply.sheetTop()).toBe(421 + SHEET_GAP);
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
