import { afterEach, describe, expect, it, vi } from 'vitest';
import { watchKeyboard } from './browserPaneGeometry';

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
