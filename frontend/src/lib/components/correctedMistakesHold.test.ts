import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { focusSeen, holdPlace, movedOn } from './correctedMistakesRead';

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

describe('movedOn', () => {
	let box: HTMLElement;
	let retry: HTMLButtonElement;
	let top = 0;
	const pressed = () => {
		box = document.body.appendChild(document.createElement('div'));
		retry = box.appendChild(document.createElement('button'));
		box.append('Outcomes');
		top = 200; box.scrollTop = 300;
		retry.getBoundingClientRect = () => ({ top }) as DOMRect;
		retry.focus();
		return movedOn(box, retry);
	};
	afterEach(() => { getSelection()?.removeAllRanges(); document.body.replaceChildren(); });
	const sends = (event: Event) => box.dispatchEvent(event);

	it('is false for someone who stayed, whatever the browser scrolled to keep the line in place', () => {
		const left = pressed();
		expect(left.gone()).toBe(false);
		box.scrollTop = 340;
		expect(left.gone()).toBe(false);
		retry.remove();
		expect(document.activeElement).toBe(document.body);
		box.scrollTop = 300;
		expect(left.gone()).toBe(false);
	});
	it('is true after a scroll', () => {
		const left = pressed();
		box.scrollTop = 420; top = 80;
		expect(left.gone()).toBe(true);
	});
	it('is true once the focus is on something else', () => {
		const left = pressed();
		box.appendChild(document.createElement('input')).focus();
		expect(left.gone()).toBe(true);
	});
	it.each(['pointerdown', 'touchstart', 'wheel', 'keydown'])('is true after a %s anywhere, even one a control keeps to itself', (type) => {
		const left = pressed();
		box.addEventListener(type, (event) => event.stopPropagation());
		sends(type === 'keydown' ? new KeyboardEvent(type, { key: 'a', bubbles: true }) : new Event(type, { bubbles: true }));
		expect(left.gone()).toBe(true);
	});
	it('is false while the key that pressed is still held down', () => {
		const left = pressed();
		sends(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, repeat: true }));
		expect(left.gone()).toBe(false);
	});
	it('is true once words are selected with no input, and false when a press clears a selection', () => {
		let left = pressed();
		getSelection()!.selectAllChildren(box);
		document.dispatchEvent(new Event('selectionchange'));
		expect(left.gone()).toBe(true);
		left = movedOn(box, retry);
		getSelection()!.removeAllRanges();
		document.dispatchEvent(new Event('selectionchange'));
		expect(left.gone()).toBe(false);
	});
	it('goes on listening once asked, until it is stopped', () => {
		const left = pressed(), stopped = movedOn(box, retry);
		expect(left.gone()).toBe(false);
		stopped.stop();
		sends(new Event('pointerdown', { bubbles: true }));
		expect([left.gone(), stopped.gone()]).toEqual([true, false]);
		left.stop();
	});
	it('does not take the section’s own change for the person, and forgets nothing they did before it', async () => {
		const left = pressed();
		const heading = box.appendChild(document.createElement('input'));
		const draws = async () => { box.scrollTop += 60; top += 60; heading.focus(); };
		await left.ours(draws);
		expect(left.gone()).toBe(false);
		sends(new Event('wheel', { bubbles: true }));
		await left.ours(draws);
		expect(left.gone()).toBe(true);
		left.stop();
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
