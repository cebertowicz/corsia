import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { landOnFirstRunOpening, observeLayoutGrowth } from './messageListLayout';

function transcript() {
	const el = document.createElement('div');
	el.innerHTML = '<div data-message-id="opening" data-first-run-opening></div><div data-message-id="reply"></div>';
	const opening = el.querySelector<HTMLElement>('[data-message-id="opening"]')!;
	opening.scrollIntoView = vi.fn();
	return { el, opening };
}

describe('landOnFirstRunOpening', () => {
	it('lands on the first line of the designated opening message', () => {
		const { el, opening } = transcript();
		landOnFirstRunOpening(el);
		expect(opening.scrollIntoView).toHaveBeenCalledWith({ block: 'start' });
	});

	it('does not invent a landing target when the opening row is absent', () => {
		const { el } = transcript();
		el.querySelector('[data-first-run-opening]')?.remove();
		expect(() => landOnFirstRunOpening(el)).not.toThrow();
	});
});

let grow: (height: number) => void;
let frames: FrameRequestCallback[];
let container: HTMLElement;

beforeEach(() => {
	frames = [];
	vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => frames.push(callback));
	vi.stubGlobal('cancelAnimationFrame', () => {});
	container = document.createElement('div');
	container.innerHTML = '<div class="input-floater"></div>';
	const floater = container.firstElementChild as HTMLElement;
	let height = 40;
	floater.getBoundingClientRect = () => ({ height }) as DOMRect;
	vi.stubGlobal('ResizeObserver', class {
		constructor(seen: ResizeObserverCallback) {
			grow = (next) => { height = next; seen([{ target: floater } as unknown as ResizeObserverEntry], this as never); };
		}
		observe() {}
		disconnect() {}
	});
});
afterEach(() => vi.unstubAllGlobals());

describe('a composer that grows under a chat at its live edge', () => {
	it('is followed on the next frame', () => {
		const follow = vi.fn();
		observeLayoutGrowth(container, () => true, follow, () => 1);
		grow(80);
		frames.forEach((frame) => frame(0));
		expect(follow).toHaveBeenCalledTimes(1);
	});

	it('is not followed once the reader has moved, or gone to a message, before that frame', () => {
		const follow = vi.fn();
		let epoch = 1;
		observeLayoutGrowth(container, () => true, follow, () => epoch);
		grow(80);
		epoch++;
		frames.forEach((frame) => frame(0));
		expect(follow).not.toHaveBeenCalled();
	});
});
