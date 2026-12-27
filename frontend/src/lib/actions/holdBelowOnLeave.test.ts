import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { holdBelowOnLeave } from './holdBelowOnLeave';

let scroller: HTMLElement;
let node: HTMLElement;
let height: number;
/** What the page holds besides the node: 1,000 px of it, in a window 400 px tall. */
const REST = 1000, WINDOW = 400;
const end = () => REST + height - WINDOW;
let observers: { fire: () => void; live: boolean }[];

beforeEach(() => {
	scroller = document.createElement('div');
	node = document.createElement('ul');
	scroller.append(node, document.createElement('p'));
	height = 40;
	observers = [];
	node.getBoundingClientRect = () => ({ height }) as DOMRect;
	// WebKit's style object has no overflowAnchor; the test DOM's own does.
	Object.defineProperty(scroller, 'style', { value: {}, configurable: true });
	// A scroller that keeps whole pixels and stops at its top and its end, as a real one does: when the page gets shorter
	// than where it stands, it moves up to the new end by itself.
	let top = 0;
	Object.defineProperties(scroller, {
		scrollTop: { get: () => (top = Math.min(top, Math.round(end()))), set: (to: number) => { top = Math.max(0, Math.min(Math.round(to), Math.round(end()))); } },
		scrollHeight: { get: () => Math.round(REST + height) },
		clientHeight: { get: () => WINDOW },
	});
	vi.stubGlobal('ResizeObserver', class {
		entry: { fire: () => void; live: boolean };
		constructor(fire: () => void) { this.entry = { fire, live: false }; observers.push(this.entry); }
		observe() { this.entry.live = true; }
		disconnect() { this.entry.live = false; }
	});
});
afterEach(() => vi.unstubAllGlobals());

const leave = () => node.dispatchEvent(new CustomEvent('outrostart'));
const shrinkTo = (to: number) => { height = to; observers.forEach((o) => o.live && o.fire()); };

describe('holdBelowOnLeave', () => {
	it('gives the scroller back what the leaving node loses, frame by frame, whole pixels included', () => {
		scroller.scrollTop = 300;
		const action = holdBelowOnLeave(node)!;
		leave();
		const lost: number[] = [];
		for (const to of [33.4, 21.7, 9.3, 0.4]) { shrinkTo(to); lost.push(Math.abs(300 - scroller.scrollTop - (40 - to))); }
		expect(Math.max(...lost)).toBeLessThanOrEqual(0.5);
		action.destroy();
		expect(scroller.scrollTop).toBe(260);
		expect(observers.every((o) => !o.live)).toBe(true);
	});

	it.each([[0, 'at its end'], [15, 'within the lost height of its end'], [60, 'just past that']])('gives back only what the browser has not, %i px from the end (%s)', (short) => {
		const start = end() - short;
		scroller.scrollTop = start;
		const action = holdBelowOnLeave(node)!;
		leave();
		for (const to of [33.4, 21.7, 9.3, 0.4]) { shrinkTo(to); expect(Math.abs(start - scroller.scrollTop - (40 - to))).toBeLessThanOrEqual(1); }
		height = 0;
		action.destroy();
		expect(scroller.scrollTop).toBe(start - 40);
	});

	it.each([0, 15, 60])('does the same in one step when the node only fades, %i px from the end', (short) => {
		const start = end() - short;
		scroller.scrollTop = start;
		const action = holdBelowOnLeave(node)!;
		leave();
		height = 0;
		action.destroy();
		expect(scroller.scrollTop).toBe(start - 40);
	});

	it('follows a reader who scrolls while the node leaves', () => {
		scroller.scrollTop = 300;
		const action = holdBelowOnLeave(node)!;
		leave();
		shrinkTo(20);
		scroller.scrollTop -= 100;
		height = 0;
		action.destroy();
		expect(scroller.scrollTop).toBe(160);
	});

	it('gives back everything at once when the node only fades and is then removed', () => {
		scroller.scrollTop = 300;
		const action = holdBelowOnLeave(node)!;
		leave();
		action.destroy();
		expect(scroller.scrollTop).toBe(260);
	});

	it('leaves a scroller at its top alone, and stops at the top', () => {
		const action = holdBelowOnLeave(node)!;
		leave();
		shrinkTo(10);
		expect(scroller.scrollTop).toBe(0);
		scroller.scrollTop = 4;
		action.destroy();
		expect(scroller.scrollTop).toBe(0);
	});

	it('moves nothing when the node is removed without leaving, as when another document takes its place', () => {
		scroller.scrollTop = 300;
		holdBelowOnLeave(node)!.destroy();
		expect(scroller.scrollTop).toBe(300);
	});

	it('steps aside where the browser anchors scrolling itself', () => {
		Object.defineProperty(scroller, 'style', { value: { overflowAnchor: '' } });
		scroller.scrollTop = 300;
		expect(holdBelowOnLeave(node)).toBeUndefined();
		leave();
		expect(observers).toEqual([]);
	});
});
