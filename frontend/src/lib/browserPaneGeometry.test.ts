import { afterEach, describe, expect, it, vi } from 'vitest';
import { keyboardLift, watchKeyboard } from './browserPaneGeometry';

describe('keyboardLift', () => {
	afterEach(() => vi.unstubAllGlobals());
	const keyboard = (height: number, offsetTop = 0) => {
		vi.stubGlobal('innerHeight', 852);
		return { height, offsetTop } as VisualViewport;
	};

	it('raises a field the keyboard covers until it clears the keyboard, with a small gap', () => {
		expect(keyboardLift({ top: 620, bottom: 660 }, 120, keyboard(472))).toBe(196);
	});

	it('leaves a field the keyboard does not cover, or a page with no keyboard open, where it is', () => {
		expect(keyboardLift({ top: 300, bottom: 340 }, 120, keyboard(472))).toBe(0);
		expect(keyboardLift({ top: 620, bottom: 660 }, 120, keyboard(852))).toBe(0);
		expect(keyboardLift({ top: 620, bottom: 660 }, 120, undefined)).toBe(0);
	});

	it('counts a visible area the phone already scrolled to the field', () => {
		expect(keyboardLift({ top: 620, bottom: 660 }, 120, keyboard(472, 200))).toBe(0);
	});

	it('never raises the field top past the top of the pane', () => {
		expect(keyboardLift({ top: 200, bottom: 700 }, 120, keyboard(472))).toBe(80);
	});

	it('never raises the canvas bottom above the keyboard top, so no empty band shows under the page', () => {
		// The lowest field ends at the canvas bottom, 852: 852 + 8 - 472 = 388 would leave an 8 px band under it.
		expect(keyboardLift({ top: 808, bottom: 852 }, 120, keyboard(472), 852)).toBe(380);
		expect(keyboardLift({ top: 808, bottom: 852 }, 120, keyboard(472))).toBe(388);
	});

	it('keeps the caret line of a field taller than the room above the keyboard in sight, under the same limits', () => {
		// A field from 300 to 720 with the pane top at 120: alone it rises 180, until its top meets the pane's top.
		expect(keyboardLift({ top: 300, bottom: 720 }, 120, keyboard(472), 852)).toBe(180);
		// Its caret line at 660-680 needs 680 + 8 - 472 = 216, so the field's top goes past the pane's top.
		expect(keyboardLift({ top: 300, bottom: 720 }, 120, keyboard(472), 852, { top: 660, bottom: 680 })).toBe(216);
		// A line the field's own lift already clears changes nothing; nor does a line in a field that fits.
		expect(keyboardLift({ top: 300, bottom: 720 }, 120, keyboard(472), 852, { top: 400, bottom: 420 })).toBe(180);
		expect(keyboardLift({ top: 400, bottom: 520 }, 120, keyboard(472), 852, { top: 420, bottom: 440 })).toBe(56);
		// The line's own top never rises past the pane's top, and the canvas cap still holds.
		expect(keyboardLift({ top: 130, bottom: 900 }, 120, keyboard(200), 852, { top: 150, bottom: 830 })).toBe(30);
		expect(keyboardLift({ top: 300, bottom: 852 }, 120, keyboard(472), 852, { top: 830, bottom: 850 })).toBe(380);
		expect(keyboardLift({ top: 300, bottom: 720 }, 120, keyboard(852), 852, { top: 660, bottom: 680 })).toBe(0);
	});

	it('leaves the lift alone when the canvas already ends above the keyboard, or the cap is not reached', () => {
		expect(keyboardLift({ top: 620, bottom: 660 }, 120, keyboard(472), 852)).toBe(196);
		expect(keyboardLift({ top: 620, bottom: 660 }, 120, keyboard(472), 400)).toBe(196);
	});
});

describe('watchKeyboard', () => {
	afterEach(() => vi.unstubAllGlobals());

	it('reports the keyboard open when it covers more than 160 pixels, and stops listening when stopped', () => {
		const viewport = Object.assign(new EventTarget(), { height: 800 });
		vi.stubGlobal('visualViewport', viewport);
		vi.stubGlobal('innerHeight', 800);
		const seen: boolean[] = [];
		const stop = watchKeyboard(open => seen.push(open));
		viewport.height = 500;
		viewport.dispatchEvent(new Event('resize'));
		viewport.height = 700;
		viewport.dispatchEvent(new Event('resize'));
		stop();
		viewport.height = 400;
		viewport.dispatchEvent(new Event('resize'));
		expect(seen).toEqual([false, true, false]);
	});

	it('reports no keyboard where the browser has no visual viewport', () => {
		vi.stubGlobal('visualViewport', undefined);
		const seen: boolean[] = [];
		watchKeyboard(open => seen.push(open))();
		expect(seen).toEqual([false]);
	});
});
