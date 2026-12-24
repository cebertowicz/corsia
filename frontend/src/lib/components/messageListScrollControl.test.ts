import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { NEAR_BOTTOM_PX } from '$lib/nearBottom';
import { MessageListScrollControl } from './messageListScrollControl';

/**
 * A pin to the live edge holds until its frame ends. Rows that arrive inside
 * that frame are the send's own (the message, a context row, the reply's first
 * line), so they never count as the reader having scrolled away (#1973).
 */

const VIEWPORT = 500;
let frames = new Map<number, FrameRequestCallback>();
let nextFrame = 1;
let realRaf: typeof requestAnimationFrame;
let realCancel: typeof cancelAnimationFrame;

function runFrames(): void {
	const pending = [...frames.values()];
	frames.clear();
	for (const frame of pending) frame(0);
}

function transcript(height: number) {
	let content = height;
	let top = 0;
	const el = {
		clientHeight: VIEWPORT,
		get scrollHeight() { return content; },
		get scrollTop() { return top; },
		set scrollTop(next: number) { top = Math.max(0, Math.min(next, content - VIEWPORT)); },
	} as HTMLElement;
	return {
		el,
		grow: (by: number) => { content += by; },
		/** The message box collapsing: the room kept for it under the rows goes, and the browser moves the view up to fit. */
		collapse: (by: number) => { content -= by; el.scrollTop = top; },
		distance: () => content - top - VIEWPORT,
	};
}

function control(el: HTMLElement) {
	const state = { nearBottom: true, ignoring: false };
	const scroll = new MessageListScrollControl(() => el, (near) => { state.nearBottom = near; }, (ignoring) => { state.ignoring = ignoring; });
	return { scroll, state };
}

beforeEach(() => {
	realRaf = globalThis.requestAnimationFrame;
	realCancel = globalThis.cancelAnimationFrame;
	frames = new Map();
	globalThis.requestAnimationFrame = ((frame: FrameRequestCallback) => { frames.set(nextFrame, frame); return nextFrame++; }) as typeof requestAnimationFrame;
	globalThis.cancelAnimationFrame = ((id: number) => { frames.delete(id); }) as typeof cancelAnimationFrame;
});

afterEach(() => {
	globalThis.requestAnimationFrame = realRaf;
	globalThis.cancelAnimationFrame = realCancel;
});

describe('a pin to the live edge', () => {
	it.each([NEAR_BOTTOM_PX - 1, NEAR_BOTTOM_PX, 157, 900])('still ends at the newest row when %i px of rows arrive inside its frame', (growth) => {
		const list = transcript(5000);
		const { scroll, state } = control(list.el);

		scroll.writeBottom();
		list.grow(growth);
		runFrames();
		expect(list.distance()).toBe(0);

		// The view moved, so its own scroll event is still to come: one more frame before the place is read.
		runFrames();
		expect(state).toEqual({ nearBottom: true, ignoring: false });
		expect(frames.size).toBe(0);
	});

	it('follows rows that keep arriving frame after frame, then lets go', () => {
		const list = transcript(5000);
		const { scroll, state } = control(list.el);

		scroll.writeBottom();
		for (const growth of [120, 200, 90]) {
			list.grow(growth);
			runFrames();
			expect(list.distance()).toBe(0);
		}
		runFrames();

		expect(state).toEqual({ nearBottom: true, ignoring: false });
		expect(frames.size).toBe(0);
	});

	it('gives way to a reader who scrolls up inside its frame', () => {
		const list = transcript(5000);
		const { scroll, state } = control(list.el);

		scroll.writeBottom();
		list.el.scrollTop = 1200;
		scroll.noteUserScroll();
		list.grow(157);
		runFrames();

		expect(list.el.scrollTop).toBe(1200);
		expect(state.nearBottom).toBe(false);
	});

	it('gives way to a scrollbar drag, which sends no wheel, touch or key once it has begun', () => {
		const list = transcript(5000);
		const { scroll, state } = control(list.el);

		scroll.writeBottom();
		const start = list.el.scrollTop;
		list.grow(24);
		list.el.scrollTop = start - 50;
		runFrames();
		// The thumb is still held, so its next move sets the place from where the drag began.
		list.el.scrollTop = start - 100;
		runFrames();

		expect(list.el.scrollTop).toBe(start - 100);
		expect(state).toEqual({ nearBottom: false, ignoring: false });
		expect(frames.size).toBe(0);
	});

	it.each([false, true])('still follows when the message box collapses and rows land before its frame ends (held for the next frame: %s)', (held) => {
		const list = transcript(5000);
		const { scroll, state } = control(list.el);
		list.el.scrollTop = 5000;

		if (held) list.collapse(122);
		scroll.writeBottom(held);
		if (!held) list.collapse(122);
		list.grow(157);
		runFrames();
		runFrames();

		expect(list.distance()).toBe(0);
		expect(state).toEqual({ nearBottom: true, ignoring: false });
	});

	it('still follows when the message box collapses and rows land a frame later, before the browser reports its own move', () => {
		const list = transcript(5000);
		const { scroll, state } = control(list.el);

		scroll.writeBottom();
		list.collapse(122);
		runFrames();
		list.grow(157);
		// The browser's scroll event for the collapse, as the transcript handles it.
		if (!state.ignoring) scroll.syncNearBottom();
		expect(state.nearBottom).toBe(true);

		runFrames();
		runFrames();
		expect(list.distance()).toBe(0);
		expect(state).toEqual({ nearBottom: true, ignoring: false });
		expect(frames.size).toBe(0);
	});

	it('gives way to a later write that places the reader somewhere else', () => {
		const list = transcript(5000);
		const { scroll, state } = control(list.el);

		scroll.writeBottom();
		scroll.beginProgrammaticScroll(() => { list.el.scrollTop = 300; });
		runFrames();

		expect(list.el.scrollTop).toBe(300);
		expect(state.nearBottom).toBe(false);
	});
});

describe('a restored place', () => {
	it('follows rows inside its frame when the reader had left at the live edge', () => {
		const list = transcript(5000);
		const { scroll, state } = control(list.el);
		list.el.scrollTop = 5000;
		scroll.captureBottomOffset();

		scroll.restoreBottomOffset();
		list.grow(157);
		runFrames();
		runFrames();

		expect(list.distance()).toBe(0);
		expect(state).toEqual({ nearBottom: true, ignoring: false });
	});

	it('keeps a reader above the live edge there when rows arrive inside its frame', () => {
		const list = transcript(5000);
		const { scroll, state } = control(list.el);
		list.el.scrollTop = 4000;
		scroll.captureBottomOffset();

		scroll.restoreBottomOffset();
		list.grow(157);
		runFrames();

		expect(list.el.scrollTop).toBe(4000);
		expect(state.nearBottom).toBe(false);
	});
});
