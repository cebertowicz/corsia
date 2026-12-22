import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { preserveNoticeScroll, SCROLL_SETTLE_MS } from './preserveNoticeScroll';

type Layout = Parameters<typeof preserveNoticeScroll>[1];
const CHAT = { height: 0, holdOnShrink: false, view: 'chat:one' };
const NOTICE_HEIGHT = 70;
const VISIBLE = { ...CHAT, height: NOTICE_HEIGHT };
const AUTO_CLEAR = { ...CHAT, holdOnShrink: true };

let resize: () => void;
const observe = vi.fn();
const unobserve = vi.fn();
let shell: HTMLElement;
let probe: HTMLElement;
let action: ReturnType<typeof preserveNoticeScroll>;
let restoreScrollEnd: (() => void) | undefined;

beforeEach(() => {
	vi.useFakeTimers();
	vi.stubGlobal('ResizeObserver', class {
		constructor(callback: () => void) { resize = callback; }
		observe = observe;
		unobserve = unobserve;
	});
	shell = document.createElement('main');
	probe = document.createElement('div');
	shell.append(probe);
	document.body.append(shell);
});

afterEach(() => {
	action?.destroy();
	action = undefined;
	shell.remove();
	restoreScrollEnd?.();
	restoreScrollEnd = undefined;
	vi.restoreAllMocks();
	vi.clearAllMocks();
	vi.unstubAllGlobals();
	vi.useRealTimers();
});

function scroller(top: number, tag = 'div', className = '') {
	const node = document.createElement(tag);
	node.className = className;
	node.setAttribute('data-notice-scroll', '');
	node.style.overflowY = 'auto';
	Object.defineProperties(node, { clientHeight: { value: 400 }, scrollHeight: { value: 1200 } });
	node.scrollTop = top;
	shell.append(node);
	return node;
}

function start(layout: Layout) {
	action = preserveNoticeScroll(probe, layout)!;
	return action;
}

function paint(height: number) {
	vi.spyOn(probe, 'getBoundingClientRect').mockReturnValue({ height } as DOMRect);
	resize();
}

const inset = () => parseFloat(shell.style.getPropertyValue('--status-reading-height'));
const fire = (node: HTMLElement, event: string) => node.dispatchEvent(new Event(event));

function disableScrollEnd(reader: HTMLElement) {
	for (let owner = Object.getPrototypeOf(reader); owner; owner = Object.getPrototypeOf(owner)) {
		const descriptor = Object.getOwnPropertyDescriptor(owner, 'onscrollend');
		if (!descriptor) continue;
		Reflect.deleteProperty(owner, 'onscrollend');
		restoreScrollEnd = () => Object.defineProperty(owner, 'onscrollend', descriptor);
		break;
	}
	expect('onscrollend' in reader).toBe(false);
}

function readerWithHeldInset(nativeScrollEnd: boolean) {
	const reader = scroller(15);
	if (nativeScrollEnd) Object.defineProperty(reader, 'onscrollend', { value: null });
	else disableScrollEnd(reader);
	start(VISIBLE).update(AUTO_CLEAR);
	return reader;
}

describe('preserveNoticeScroll', () => {
	it('compensates arrival at each measured height and marks the scroller for room', () => {
		const reader = scroller(240);
		const update = start(CHAT).update;
		update(VISIBLE);
		expect(inset()).toBe(NOTICE_HEIGHT);
		expect(reader.hasAttribute('data-notice-room')).toBe(true);
		expect(reader.hasAttribute('data-notice-shifting')).toBe(true);
		expect(observe).toHaveBeenCalledWith(probe);
		paint(30);
		expect(reader.scrollTop).toBe(270);
		paint(NOTICE_HEIGHT);
		expect(reader.scrollTop).toBe(310);
		expect(reader.hasAttribute('data-notice-shifting')).toBe(false);
	});

	it.each([false, true])('compensates clear when the reader can absorb it (automatic: %s)', (holdOnShrink) => {
		const reader = scroller(250);
		start(VISIBLE).update({ ...CHAT, holdOnShrink });
		expect(inset()).toBe(0);
		paint(0);
		expect(reader.scrollTop).toBe(180);
	});

	it('holds an automatic clear near the top, while Dismiss closes the inset', () => {
		const reader = scroller(15);
		const update = start(VISIBLE).update;
		update(AUTO_CLEAR);
		expect(inset()).toBe(NOTICE_HEIGHT);
		expect(reader.scrollTop).toBe(15);
		update(VISIBLE);
		update(CHAT);
		expect(inset()).toBe(0);
	});

	it('waits for native scrollend and releases only when the reader can absorb it', () => {
		const reader = readerWithHeldInset(true);
		reader.scrollTop = 30;
		fire(reader, 'scroll');
		fire(reader, 'scrollend');
		expect(inset()).toBe(NOTICE_HEIGHT);
		reader.scrollTop = 140;
		fire(reader, 'scroll');
		vi.advanceTimersByTime(SCROLL_SETTLE_MS);
		expect(inset()).toBe(NOTICE_HEIGHT);
		fire(reader, 'scrollend');
		expect(inset()).toBe(0);
		paint(0);
		expect(reader.scrollTop).toBe(70);
	});

	it('restarts the fallback on each scroll and waits for the full quiet period', () => {
		const reader = readerWithHeldInset(false);
		reader.scrollTop = 100;
		fire(reader, 'scroll');
		vi.advanceTimersByTime(SCROLL_SETTLE_MS - 1);
		reader.scrollTop = 140;
		fire(reader, 'scroll');
		vi.advanceTimersByTime(SCROLL_SETTLE_MS - 1);
		expect(inset()).toBe(NOTICE_HEIGHT);
		expect(reader.scrollTop).toBe(140);
		vi.advanceTimersByTime(1);
		expect(inset()).toBe(0);
		paint(0);
		expect(reader.scrollTop).toBe(70);
	});

	it('waits until the last finger lifts after scrolling has settled', () => {
		const reader = readerWithHeldInset(true);
		fire(reader, 'touchstart');
		reader.scrollTop = 140;
		fire(reader, 'scroll');
		fire(reader, 'scrollend');
		reader.dispatchEvent(new TouchEvent('touchend', { touches: [{} as Touch] }));
		expect(inset()).toBe(NOTICE_HEIGHT);
		reader.dispatchEvent(new TouchEvent('touchend'));
		expect(inset()).toBe(0);
		paint(0);
		expect(reader.scrollTop).toBe(70);
	});

	it('drops the held inset and the queued settle on a view change without shifting the new reader', () => {
		const reader = scroller(130);
		disableScrollEnd(reader);
		const update = start(CHAT).update;
		update(VISIBLE);
		paint(NOTICE_HEIGHT);
		reader.scrollTop = 15;
		update(AUTO_CLEAR);
		reader.scrollTop = 140;
		fire(reader, 'scroll');
		expect(vi.getTimerCount()).toBe(1);
		update({ ...CHAT, view: 'chat:two' });
		expect(vi.getTimerCount()).toBe(0);
		expect(inset()).toBe(0);
		expect(reader.hasAttribute('data-notice-room')).toBe(false);
		paint(0);
		expect(reader.scrollTop).toBe(140);
	});

	it('returns only the added inset to a new Settings section and keeps the desktop list steady', () => {
		const content = scroller(210, 'div', 'settings-content');
		const list = scroller(20, 'nav', 'desktop-nav');
		const update = start({ ...CHAT, height: 40, view: 'settings:general' }).update;
		update({ ...VISIBLE, view: 'settings:general' });
		paint(NOTICE_HEIGHT);
		expect(content.scrollTop).toBe(240);
		expect(list.scrollTop).toBe(50);
		update({ ...VISIBLE, view: 'settings:projects:two' });
		expect(content.scrollTop).toBe(210);
		expect(list.scrollTop).toBe(50);
		expect(content.hasAttribute('data-notice-room')).toBe(false);
		expect(list.hasAttribute('data-notice-room')).toBe(true);
		expect(inset()).toBe(NOTICE_HEIGHT);
	});

	it('cleans up its timer, listener, observation, marks and inset on destroy', () => {
		const reader = scroller(15);
		disableScrollEnd(reader);
		const mounted = start(CHAT);
		mounted.update(VISIBLE);
		reader.scrollTop = 16;
		fire(reader, 'scroll');
		expect(vi.getTimerCount()).toBe(1);
		mounted.destroy();
		action = undefined;
		expect(vi.getTimerCount()).toBe(0);
		expect(unobserve).toHaveBeenLastCalledWith(probe);
		expect(reader.hasAttribute('data-notice-room')).toBe(false);
		expect(reader.hasAttribute('data-notice-shifting')).toBe(false);
		expect(shell.style.getPropertyValue('--status-reading-height')).toBe('');
		fire(reader, 'scroll');
		expect(vi.getTimerCount()).toBe(0);
	});
});
