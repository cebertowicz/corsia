import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { holdBelowOnLeave } from './holdBelowOnLeave';

let scroller: HTMLElement;
let node: HTMLElement;
let height: number;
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
	// A scroller that keeps whole pixels and stops at its top, as a real one does.
	let top = 0;
	Object.defineProperty(scroller, 'scrollTop', { get: () => top, set: (to: number) => { top = Math.max(0, Math.round(to)); } });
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
