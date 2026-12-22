import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { preserveNoticeScroll, SCROLL_SETTLE_MS } from './preserveNoticeScroll';

type Layout = Parameters<typeof preserveNoticeScroll>[1];
const EMPTY = { height: 0, holdOnShrink: false, view: 'first' };
const NOTICE = { ...EMPTY, height: 70 };
const AUTO_CLEAR = { ...EMPTY, holdOnShrink: true };
const INSET = '--status-reading-height';
const ROOM = 'data-notice-room';

let shell: HTMLElement;
let action: ReturnType<typeof preserveNoticeScroll> | undefined;
let restoreScrollEnd: (() => void) | undefined;

beforeEach(() => {
	vi.useFakeTimers();
	shell = document.createElement('main');
	document.body.append(shell);
});

afterEach(() => {
	action?.destroy();
	action = undefined;
	shell.remove();
	restoreScrollEnd?.();
	restoreScrollEnd = undefined;
	vi.useRealTimers();
});

const inset = () => parseFloat(shell.style.getPropertyValue(INSET));
const fire = (reader: HTMLElement, type: string) => reader.dispatchEvent(new Event(type));

function scroller(top: number, mark = '', native = true) {
	const reader = document.createElement('div');
	reader.setAttribute('data-notice-scroll', mark);
	reader.style.overflowY = 'auto';
	Object.defineProperties(reader, {
		clientHeight: { value: 400 },
		scrollTop: {
			get: () => top,
			set: (next: number) => { top = Math.max(0, next); },
		},
	});
	if (native) Object.defineProperty(reader, 'onscrollend', { value: null });
	else disableScrollEnd(reader);
	shell.append(reader);
	return reader;
}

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

function mount(layout: Layout = EMPTY) {
	action = preserveNoticeScroll(shell, layout);
	return action;
}

function heldInset(native: boolean) {
	const reader = scroller(15, '', native);
	mount(NOTICE).update(AUTO_CLEAR);
	return reader;
}

describe('preserveNoticeScroll', () => {
	it('applies arrival and later height changes with the matching offset in one step', () => {
		const reader = scroller(240);
		const update = mount().update;
		update(NOTICE);
		expect(inset()).toBe(70);
		expect(reader.scrollTop).toBe(310);
		expect(reader.hasAttribute(ROOM)).toBe(true);
		update({ ...NOTICE, height: 95 });
		expect(inset()).toBe(95);
		expect(reader.scrollTop).toBe(335);
		expect(reader.hasAttribute('data-notice-shifting')).toBe(false);
	});

	it.each([EMPTY, AUTO_CLEAR])('compensates a resting reader that can absorb a clear ($holdOnShrink)', (layout) => {
		const reader = scroller(250);
		mount(NOTICE).update(layout);
		expect(inset()).toBe(0);
		expect(reader.scrollTop).toBe(180);
	});

	it('holds an automatic clear at the top and closes the space on Dismiss', () => {
		const reader = scroller(0);
		const update = mount(NOTICE).update;
		update(AUTO_CLEAR);
		expect(inset()).toBe(70);
		expect(reader.scrollTop).toBe(0);
		update(NOTICE);
		update(EMPTY);
		expect(inset()).toBe(0);
		expect(reader.scrollTop).toBe(0);
	});

	it('leaves a scrolling reader alone on arrival and applies the inset on scrollend', () => {
		const reader = scroller(240);
		const update = mount().update;
		reader.scrollTop = 265;
		fire(reader, 'scroll');
		update(NOTICE);
		expect(inset()).toBe(0);
		expect(reader.scrollTop).toBe(265);
		fire(reader, 'scrollend');
		expect(inset()).toBe(70);
		expect(reader.scrollTop).toBe(335);
	});

	it.each([EMPTY, AUTO_CLEAR])('defers a clear during scrolling ($holdOnShrink)', (layout) => {
		const reader = scroller(250);
		const update = mount(NOTICE).update;
		reader.scrollTop = 280;
		fire(reader, 'scroll');
		update(layout);
		expect(inset()).toBe(70);
		expect(reader.scrollTop).toBe(280);
		fire(reader, 'scrollend');
		expect(inset()).toBe(0);
		expect(reader.scrollTop).toBe(210);
	});

	it('leaves the inset alone if arrival and clear happen within one scroll', () => {
		const reader = scroller(240);
		const update = mount().update;
		fire(reader, 'scroll');
		update(NOTICE);
		expect(inset()).toBe(0);
		update(AUTO_CLEAR);
		fire(reader, 'scrollend');
		expect(inset()).toBe(0);
		expect(reader.scrollTop).toBe(240);
		expect(reader.hasAttribute(ROOM)).toBe(false);
	});

	it('waits for the last resting finger to lift before applying arrival', () => {
		const reader = scroller(240);
		const update = mount().update;
		fire(reader, 'touchstart');
		update(NOTICE);
		expect(inset()).toBe(0);
		expect(reader.scrollTop).toBe(240);
		reader.dispatchEvent(new TouchEvent('touchend', { touches: [{} as Touch] }));
		expect(inset()).toBe(0);
		reader.dispatchEvent(new TouchEvent('touchend'));
		expect(inset()).toBe(70);
		expect(reader.scrollTop).toBe(310);
	});

	it('waits for a nested editor scroller to settle after touch lifts', () => {
		const wrapper = scroller(0);
		wrapper.style.overflowY = 'hidden';
		const reader = document.createElement('div');
		Object.defineProperty(reader, 'onscrollend', { value: null });
		wrapper.append(reader);
		const update = mount().update;
		fire(reader, 'touchstart');
		fire(reader, 'scroll');
		update(NOTICE);
		reader.dispatchEvent(new TouchEvent('touchend'));
		expect(inset()).toBe(0);
		fire(reader, 'scrollend');
		expect(inset()).toBe(70);
		expect(wrapper.scrollTop).toBe(0);
	});

	it('stops waiting for a nested scroller that is removed before its scrollend', () => {
		const reader = scroller(240);
		const nested = document.createElement('div');
		Object.defineProperty(nested, 'onscrollend', { value: null });
		reader.append(nested);
		const update = mount().update;
		fire(nested, 'scroll');
		nested.remove();
		update(NOTICE);
		expect(inset()).toBe(70);
		expect(reader.scrollTop).toBe(310);
	});

	it('releases a held clear on native scrollend when the reader can absorb it', () => {
		const reader = heldInset(true);
		reader.scrollTop = 30;
		fire(reader, 'scroll');
		fire(reader, 'scrollend');
		expect(inset()).toBe(70);
		reader.scrollTop = 140;
		fire(reader, 'scroll');
		vi.advanceTimersByTime(SCROLL_SETTLE_MS);
		expect(inset()).toBe(70);
		fire(reader, 'scrollend');
		expect(inset()).toBe(0);
		expect(reader.scrollTop).toBe(70);
	});

	it('restarts the fallback quiet period with each scroll', () => {
		const reader = heldInset(false);
		reader.scrollTop = 100;
		fire(reader, 'scroll');
		vi.advanceTimersByTime(SCROLL_SETTLE_MS - 1);
		reader.scrollTop = 140;
		fire(reader, 'scroll');
		vi.advanceTimersByTime(SCROLL_SETTLE_MS - 1);
		expect(inset()).toBe(70);
		expect(reader.scrollTop).toBe(140);
		vi.advanceTimersByTime(1);
		expect(inset()).toBe(0);
		expect(reader.scrollTop).toBe(70);
	});

	it('resets a held inset and cancels the fallback on view change without compensating an unvalued mark', () => {
		const reader = scroller(15, '', false);
		const update = mount(NOTICE).update;
		update(AUTO_CLEAR);
		reader.scrollTop = 140;
		fire(reader, 'scroll');
		expect(vi.getTimerCount()).toBe(1);
		update({ ...EMPTY, view: 'second' });
		expect(vi.getTimerCount()).toBe(0);
		expect(inset()).toBe(0);
		expect(reader.scrollTop).toBe(140);
	});

	it('returns only the inset added since opening when a valued mark changes', () => {
		const reader = scroller(210, 'old-content');
		const update = mount({ ...NOTICE, height: 40 }).update;
		update(NOTICE);
		expect(reader.scrollTop).toBe(240);
		reader.setAttribute('data-notice-scroll', 'new-content');
		update({ ...NOTICE, view: 'second' });
		expect(inset()).toBe(70);
		expect(reader.scrollTop).toBe(210);
		expect(reader.hasAttribute(ROOM)).toBe(false);
	});

	it('preserves a surviving valued mark when the view changes', () => {
		const reader = scroller(20, 'list');
		const update = mount({ ...NOTICE, height: 40 }).update;
		update(NOTICE);
		update({ ...NOTICE, view: 'second' });
		expect(reader.scrollTop).toBe(50);
		expect(reader.hasAttribute(ROOM)).toBe(true);
		update({ ...NOTICE, height: 60, view: 'third' });
		expect(reader.scrollTop).toBe(40);
	});

	it('cleans up its timer, listeners, room marks and inset on destroy', () => {
		const reader = scroller(15, '', false);
		const mounted = mount();
		mounted.update(NOTICE);
		fire(reader, 'scroll');
		expect(vi.getTimerCount()).toBe(1);
		mounted.destroy();
		action = undefined;
		expect(vi.getTimerCount()).toBe(0);
		expect(reader.hasAttribute(ROOM)).toBe(false);
		expect(shell.style.getPropertyValue(INSET)).toBe('');
		fire(reader, 'scroll');
		expect(vi.getTimerCount()).toBe(0);
	});
});
