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

beforeEach(() => {
	vi.useFakeTimers();
	shell = document.createElement('main');
	document.body.append(shell);
});

afterEach(() => {
	action?.destroy();
	action = undefined;
	shell.remove();
	document.querySelectorAll('[data-popover]').forEach(card => card.remove());
	vi.useRealTimers();
});

const inset = () => parseFloat(shell.style.getPropertyValue(INSET));
const fire = (reader: HTMLElement, type: string) => reader.dispatchEvent(new Event(type));
const settle = () => {
	vi.advanceTimersByTime(SCROLL_SETTLE_MS);
	vi.advanceTimersToNextFrame();
};
const mouse = (target: EventTarget, type: string, buttons: number) =>
	target.dispatchEvent(new MouseEvent(type, { bubbles: true, buttons }));

/** A touch event at the element the finger started on. `resting` counts fingers still down on that element. */
function touch(target: HTMLElement, type: 'touchstart' | 'touchend' | 'touchcancel', resting = 0) {
	const event = new Event(type, { bubbles: true });
	Object.defineProperty(event, 'targetTouches', { value: Array.from({ length: resting }) });
	target.dispatchEvent(event);
}

/** An unmarked box that scrolls inside a reader. Like a browser, it has no height once it leaves the page. */
function nestedScroller(reader: HTMLElement) {
	const nested = document.createElement('div');
	Object.defineProperty(nested, 'clientHeight', { get: () => (nested.isConnected ? 200 : 0) });
	reader.append(nested);
	return nested;
}

function scroller(top: number, mark = '') {
	const reader = document.createElement('div');
	reader.setAttribute('data-notice-scroll', mark);
	reader.style.overflowY = 'auto';
	Object.defineProperties(reader, {
		clientHeight: { value: 400 },
		scrollTop: {
			configurable: true,
			get: () => top,
			set: (next: number) => { top = Math.max(0, next); },
		},
	});
	shell.append(reader);
	return reader;
}

/** A card floats over the page, outside the shell. */
function floatingCard() {
	const card = document.createElement('div');
	const [field, send] = [document.createElement('textarea'), document.createElement('button')];
	card.setAttribute('data-popover', '');
	card.append(field, send);
	document.body.append(card);
	return { card, field, send };
}

function mount(layout: Layout = EMPTY) {
	action = preserveNoticeScroll(shell, layout);
	return action;
}

function heldInset() {
	const reader = scroller(15);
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

	it('marks the shell while an offset is written, so no transition holds back the new heights', () => {
		const reader = scroller(240);
		const marked: boolean[] = [];
		const offset = Object.getOwnPropertyDescriptor(reader, 'scrollTop')!;
		vi.spyOn(reader, 'scrollTop', 'set').mockImplementation((top) => {
			marked.push(shell.hasAttribute('data-notice-shifting'));
			offset.set!.call(reader, top);
		});
		mount().update(NOTICE);
		expect(marked.length).toBeGreaterThan(0);
		expect(marked.every(Boolean)).toBe(true);
		expect(reader.scrollTop).toBe(310);
		expect(shell.hasAttribute('data-notice-shifting')).toBe(false);
	});

	it('lays the new heights out under the mark when it writes no offset, as over the document editor', () => {
		const laidOut: string[] = [];
		const update = mount().update;
		vi.spyOn(shell, 'offsetHeight', 'get').mockImplementation(() => {
			if (shell.hasAttribute('data-notice-shifting')) laidOut.push(shell.style.getPropertyValue(INSET));
			return 0;
		});
		update(NOTICE);
		expect(laidOut).toEqual(['70px']);
		expect(shell.hasAttribute('data-notice-shifting')).toBe(false);
	});

	it.each([EMPTY, AUTO_CLEAR])('compensates a resting reader that can absorb a clear ($holdOnShrink)', (layout) => {
		const reader = scroller(250);
		mount(NOTICE).update(layout);
		expect(inset()).toBe(0);
		expect(reader.scrollTop).toBe(180);
	});

	it('closes the space at once when Open cleared the notice, though the press has only just ended', () => {
		const reader = scroller(300);
		const layout = mount(NOTICE);
		reader.scrollTop = 300;
		touch(reader, 'touchstart');
		touch(reader, 'touchend');
		layout.update({ ...EMPTY, atOnce: true });
		expect(inset()).toBe(0);
		expect(reader.scrollTop).toBe(230);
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

	it('leaves a scrolling reader alone on arrival and applies the inset once it rests', () => {
		const reader = scroller(240);
		const update = mount().update;
		reader.scrollTop = 265;
		fire(reader, 'scroll');
		update(NOTICE);
		expect(inset()).toBe(0);
		expect(reader.scrollTop).toBe(265);
		settle();
		expect(inset()).toBe(70);
		expect(reader.scrollTop).toBe(335);
		expect(vi.getTimerCount()).toBe(0);
	});

	it.each([EMPTY, AUTO_CLEAR])('defers a clear during scrolling ($holdOnShrink)', (layout) => {
		const reader = scroller(250);
		const update = mount(NOTICE).update;
		reader.scrollTop = 280;
		fire(reader, 'scroll');
		update(layout);
		expect(inset()).toBe(70);
		expect(reader.scrollTop).toBe(280);
		settle();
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
		settle();
		expect(inset()).toBe(0);
		expect(reader.scrollTop).toBe(240);
		expect(reader.hasAttribute(ROOM)).toBe(false);
	});

	it('waits for the last resting finger to lift before applying arrival', () => {
		const reader = scroller(240);
		const update = mount().update;
		touch(reader, 'touchstart', 1);
		touch(reader, 'touchstart', 2);
		update(NOTICE);
		expect(inset()).toBe(0);
		expect(reader.scrollTop).toBe(240);
		touch(reader, 'touchend', 1);
		expect(inset()).toBe(0);
		touch(reader, 'touchend');
		// The tap's click comes after the lift, and must find what the finger was on.
		expect(inset()).toBe(0);
		settle();
		expect(inset()).toBe(70);
		expect(reader.scrollTop).toBe(310);
	});

	it('waits for fingers on different elements, one outside the readers included', () => {
		const reader = scroller(240);
		const nested = nestedScroller(reader);
		const header = document.createElement('header');
		shell.append(header);
		const update = mount().update;
		touch(header, 'touchstart', 1);
		touch(nested, 'touchstart', 1);
		update(NOTICE);
		touch(nested, 'touchcancel');
		settle();
		expect(inset()).toBe(0);
		touch(header, 'touchend');
		settle();
		expect(inset()).toBe(70);
	});

	it('waits for a nested editor scroller to settle after touch lifts', () => {
		const wrapper = scroller(0);
		wrapper.style.overflowY = 'hidden';
		const reader = nestedScroller(wrapper);
		const update = mount().update;
		touch(reader, 'touchstart', 1);
		fire(reader, 'scroll');
		update(NOTICE);
		touch(reader, 'touchend');
		expect(inset()).toBe(0);
		settle();
		expect(inset()).toBe(70);
		expect(wrapper.scrollTop).toBe(0);
	});

	it.each(['before', 'after'])('makes room when a scrolling box is removed %s the notice arrives', (order) => {
		const reader = scroller(240);
		const nested = nestedScroller(reader);
		const update = mount().update;
		fire(nested, 'scroll');
		if (order === 'before') nested.remove();
		update(NOTICE);
		expect(inset()).toBe(0);
		// The removal is the last thing that happens: no update or scroll follows it.
		if (order === 'after') nested.remove();
		settle();
		expect(inset()).toBe(70);
		expect(reader.scrollTop).toBe(310);
		expect(vi.getTimerCount()).toBe(0);
	});

	it('holds while a mouse button is down, as on a resting scrollbar thumb', () => {
		const reader = scroller(240);
		const update = mount().update;
		mouse(reader, 'mousedown', 1);
		fire(reader, 'scroll');
		update(NOTICE);
		settle();
		mouse(window, 'mousemove', 1);
		expect(inset()).toBe(0);
		mouse(window, 'mouseup', 0);
		settle();
		expect(inset()).toBe(70);
		expect(reader.scrollTop).toBe(310);
	});

	it('ends the hold when the release was missed', () => {
		const reader = scroller(240);
		const update = mount().update;
		mouse(reader, 'mousedown', 1);
		update(NOTICE);
		expect(inset()).toBe(0);
		mouse(window, 'mousemove', 0);
		settle();
		expect(inset()).toBe(70);
	});

	it('leaves the page alone while the person is in a floating card, and makes room once they leave it', () => {
		const reader = scroller(240);
		const { card, field, send } = floatingCard();
		const update = mount().update;
		field.focus();
		update(NOTICE);
		fire(reader, 'scroll');
		settle();
		expect(inset()).toBe(0);
		// Moving on to Send keeps it: the button must still be there when it is pressed.
		send.focus();
		settle();
		expect(inset()).toBe(0);
		send.blur();
		settle();
		expect(inset()).toBe(70);
		expect(reader.scrollTop).toBe(310);
		field.focus();
		update(EMPTY);
		settle();
		expect(inset()).toBe(70);
		update(NOTICE);
		card.remove();
		settle();
		expect(inset()).toBe(70);
	});

	it('leaves a pane beside the chat alone, and makes room in the chat even while a card is in use', () => {
		const chat = scroller(240);
		const document_ = scroller(180);
		const pane = document.createElement('div');
		pane.setAttribute('data-notice-clear', '');
		shell.append(pane);
		pane.append(document_);
		const update = mount().update;
		floatingCard().field.focus();
		// The pane is scrolling: nothing in it changes, so the chat needn't wait for it.
		fire(document_, 'scroll');
		update(NOTICE);
		expect(inset()).toBe(70);
		expect(chat.scrollTop).toBe(310);
		expect(document_.scrollTop).toBe(180);
		expect(document_.hasAttribute(ROOM)).toBe(false);
		update(EMPTY);
		expect(chat.scrollTop).toBe(240);
		expect(document_.scrollTop).toBe(180);
	});

	it('makes room at once in a view with its own controls, a card in use or not', () => {
		scroller(0);
		const bar = document.createElement('div');
		bar.setAttribute('data-notice-controls', '');
		shell.append(bar);
		const update = mount().update;
		floatingCard().field.focus();
		update(NOTICE);
		expect(inset()).toBe(70);
		update(EMPTY);
		expect(inset()).toBe(0);
	});

	it('makes room when the card goes with the focus still in it', async () => {
		scroller(240);
		const { card, field } = floatingCard();
		const update = mount().update;
		field.focus();
		update(NOTICE);
		for (const type of ['focusin', 'focusout']) document.addEventListener(type, (event) => event.stopImmediatePropagation(), { capture: true, once: true });
		card.remove();
		await Promise.resolve();
		settle();
		expect(inset()).toBe(70);
	});

	it('keeps the target of a press that closes a card in place until the press ends', () => {
		scroller(240);
		const { field } = floatingCard();
		const tab = document.createElement('button');
		shell.append(tab);
		const update = mount().update;
		field.focus();
		update(NOTICE);
		tab.focus();
		mouse(tab, 'mousedown', 1);
		settle();
		expect(inset()).toBe(0);
		mouse(window, 'mouseup', 0);
		expect(inset()).toBe(0);
		settle();
		expect(inset()).toBe(70);
	});

	it('follows a new view at once, a card open or not', () => {
		scroller(240);
		const { field } = floatingCard();
		const update = mount().update;
		field.focus();
		update(NOTICE);
		expect(inset()).toBe(0);
		update({ ...NOTICE, view: 'second' });
		expect(inset()).toBe(70);
	});

	it('makes room when the finger lifts from an element removed under it', () => {
		const reader = scroller(240);
		const nested = nestedScroller(reader);
		const update = mount().update;
		touch(nested, 'touchstart', 1);
		update(NOTICE);
		nested.remove();
		settle();
		expect(inset()).toBe(0);
		// A removed element still gets its own touchend, which no longer reaches the shell.
		touch(nested, 'touchend');
		settle();
		expect(inset()).toBe(70);
		expect(reader.scrollTop).toBe(310);
	});

	it('releases a held clear once the reader rests where it can absorb it', () => {
		const reader = heldInset();
		reader.scrollTop = 30;
		fire(reader, 'scroll');
		settle();
		expect(inset()).toBe(70);
		reader.scrollTop = 140;
		fire(reader, 'scroll');
		settle();
		expect(inset()).toBe(0);
		expect(reader.scrollTop).toBe(70);
	});

	it('keeps waiting when a slow frame brings another scroll after the quiet period', () => {
		const reader = scroller(240);
		const update = mount().update;
		fire(reader, 'scroll');
		update(NOTICE);
		vi.advanceTimersByTime(SCROLL_SETTLE_MS);
		expect(inset()).toBe(0);
		// The browser sends a frame's scroll events before its animation frame callbacks.
		fire(reader, 'scroll');
		vi.advanceTimersToNextFrame();
		expect(inset()).toBe(0);
		settle();
		expect(inset()).toBe(70);
		expect(vi.getTimerCount()).toBe(0);
	});

	it('restarts the quiet period with each scroll', () => {
		const reader = heldInset();
		reader.scrollTop = 100;
		fire(reader, 'scroll');
		vi.advanceTimersByTime(SCROLL_SETTLE_MS - 1);
		reader.scrollTop = 140;
		fire(reader, 'scroll');
		vi.advanceTimersByTime(SCROLL_SETTLE_MS - 1);
		expect(inset()).toBe(70);
		expect(reader.scrollTop).toBe(140);
		vi.advanceTimersByTime(1);
		vi.advanceTimersToNextFrame();
		expect(inset()).toBe(0);
		expect(reader.scrollTop).toBe(70);
	});

	it('cancels the last frame of the wait on destroy', () => {
		const reader = scroller(240);
		mount();
		fire(reader, 'scroll');
		vi.advanceTimersByTime(SCROLL_SETTLE_MS);
		expect(vi.getTimerCount()).toBe(1);
		action?.destroy();
		expect(vi.getTimerCount()).toBe(0);
	});

	it('resets a held inset and cancels the wait on view change without compensating an unvalued mark', () => {
		const reader = scroller(15);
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
		const reader = scroller(15);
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

	it('ignores a finger or button that lifts after destroy', () => {
		const reader = scroller(240);
		const mounted = mount();
		touch(reader, 'touchstart', 1);
		mouse(reader, 'mousedown', 1);
		mounted.update(NOTICE);
		mounted.destroy();
		action = undefined;
		touch(reader, 'touchend');
		mouse(window, 'mouseup', 0);
		expect(shell.style.getPropertyValue(INSET)).toBe('');
		expect(reader.scrollTop).toBe(240);
	});
});
