import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { focusSeen, holdPlace } from './correctedMistakesRead';

describe('focusSeen', () => {
	afterEach(() => document.body.replaceChildren());
	/** A window whose top is at 60, scrolled to 300, with a heading whose top is at `top`. */
	const focused = (top: number) => {
		const box = document.body.appendChild(document.createElement('div'));
		const title = box.appendChild(document.createElement('h4'));
		title.tabIndex = -1;
		box.scrollTop = 300;
		box.getBoundingClientRect = () => ({ top: 60 }) as DOMRect;
		title.getBoundingClientRect = () => ({ top }) as DOMRect;
		const scrollTo = vi.fn((to: ScrollToOptions) => { box.scrollTop = to.top!; });
		box.scrollTo = scrollTo as unknown as typeof box.scrollTo;
		focusSeen(box, title);
		expect(document.activeElement).toBe(title);
		return { box, scrollTo };
	};

	it('brings a heading above the window back into it, with room for its focus ring', () => {
		expect(focused(-40).box.scrollTop).toBe(196);
	});

	it('moves nothing for a heading already in the window', () => {
		const { box, scrollTo } = focused(64);
		expect(scrollTo).not.toHaveBeenCalled();
		expect(box.scrollTop).toBe(300);
	});
});

/** The page moves by `shift` each time its content changes, as a section read again above the row does. */
describe('holdPlace', () => {
	let page: HTMLElement;
	let box: HTMLElement;
	let shift = 0;
	const done = vi.fn();
	const apply = vi.fn(() => { box.scrollTop += shift; });
	const change = async () => { page.append(document.createElement('p')); await Promise.resolve(); };
	const scrolled = () => box.dispatchEvent(new Event('scroll'));

	beforeEach(() => {
		vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
		box = document.body.appendChild(document.createElement('div'));
		page = box.appendChild(document.createElement('div'));
		box.scrollTop = 300;
		shift = 40;
		apply.mockClear(); done.mockClear();
	});
	afterEach(() => { vi.unstubAllGlobals(); document.body.replaceChildren(); });

	it('goes on holding after a scroll it made itself', async () => {
		const stop = holdPlace(page, box, apply, done);
		await change();
		scrolled();
		await change();
		expect(box.scrollTop).toBe(380);
		expect(done).not.toHaveBeenCalled();
		stop();
	});

	it('holds through a chart that redraws at another size', async () => {
		const chart = page.appendChild(document.createElementNS('http://www.w3.org/2000/svg', 'svg'));
		const stop = holdPlace(page, box, apply, done);
		chart.setAttribute('viewBox', '0 0 640 200');
		await Promise.resolve();
		expect(box.scrollTop).toBe(340);
		stop();
	});

	it('ends at a scroll that comes with no wheel, touch, pointer or key, and leaves the page there', async () => {
		holdPlace(page, box, apply, done);
		box.scrollTop = 900;
		scrolled();
		await change();
		expect(apply).not.toHaveBeenCalled();
		expect(box.scrollTop).toBe(900);
		expect(done).toHaveBeenCalledTimes(1);
	});

	it.each(['wheel', 'touchstart', 'pointerdown', 'keydown'])('ends at a %s', async (input) => {
		holdPlace(page, box, apply, done);
		window.dispatchEvent(new Event(input));
		await change();
		expect(apply).not.toHaveBeenCalled();
		expect(done).toHaveBeenCalledTimes(1);
	});
});
