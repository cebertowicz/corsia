import { afterEach, describe, expect, it } from 'vitest';
import { scrollControlRoom } from './scrollControlRoom';

type Box = { className: string; top: number; height: number; style?: string; clipped?: number };

function size(element: HTMLElement, values: Record<string, number>): void {
	for (const [name, value] of Object.entries(values)) {
		Object.defineProperty(element, name, { configurable: true, value });
	}
}

/** jsdom lays nothing out, so each occupant states its own place. */
function slot(boxes: Box[], own: { height: number; maxHeight?: number } = { height: 0 }): HTMLElement {
	const element = document.createElement('div');
	element.style.cssText = `row-gap: 8px; ${own.maxHeight ? `max-height: ${own.maxHeight}px;` : ''}`;
	size(element, { offsetHeight: own.height, clientHeight: own.height, scrollHeight: own.height });
	for (const box of boxes) {
		const child = document.createElement('div');
		child.className = box.className;
		child.style.cssText = box.style ?? '';
		size(child, {
			offsetTop: box.top, offsetHeight: box.height,
			clientHeight: box.height, scrollHeight: box.height + (box.clipped ?? 0),
		});
		element.appendChild(child);
	}
	document.body.appendChild(element);
	return element;
}

afterEach(() => document.body.replaceChildren());

describe('the room the plain scroll arrow adds', () => {
	it('is its whole height when it is alone', () => {
		expect(scrollControlRoom(slot([{ className: 'chat-scroll-control', top: 0, height: 36 }]))).toBe(36);
	});

	it('is nothing without an arrow, and nothing for the unread form, which can stay up at the end', () => {
		expect(scrollControlRoom(slot([{ className: 'thread-host-access', top: 0, height: 44 }]))).toBe(0);
		expect(scrollControlRoom(slot([{ className: 'chat-scroll-control unread', top: 0, height: 36 }]))).toBe(0);
	});

	it('includes the gap when it has a row of its own under another control', () => {
		expect(scrollControlRoom(slot([
			{ className: 'thread-host-access', top: 0, height: 60 },
			{ className: 'chat-scroll-control', top: 68, height: 36 },
		], { height: 104 }))).toBe(44);
	});

	it('is nothing when a control beside it holds the row open', () => {
		expect(scrollControlRoom(slot([
			{ className: 'chat-scroll-control', top: 0, height: 44 },
			{ className: 'plan-progress-chip', top: 0, height: 44 },
		], { height: 44 }))).toBe(0);
	});

	it('is only what stands above a shorter control beside it', () => {
		expect(scrollControlRoom(slot([
			{ className: 'chat-scroll-control', top: 0, height: 44 },
			{ className: 'plan-progress-chip', top: 4, height: 36 },
		], { height: 44 }))).toBe(8);
	});

	it('ignores an occupant that takes no room in the slot', () => {
		expect(scrollControlRoom(slot([
			{ className: 'open-drawer', top: 0, height: 400, style: 'position: fixed;' },
			{ className: 'chat-scroll-control', top: 0, height: 36 },
		], { height: 36 }))).toBe(36);
	});

	it('gives back to a shortened occupant what that occupant will take when the arrow goes', () => {
		const boxes = (clipped: number): Box[] => [
			{ className: 'thread-host-access wide', top: 0, height: 256, clipped },
			{ className: 'chat-scroll-control', top: 264, height: 36 },
		];
		expect(scrollControlRoom(slot(boxes(200), { height: 300, maxHeight: 300 }))).toBe(0);
		expect(scrollControlRoom(slot(boxes(10), { height: 300, maxHeight: 300 }))).toBe(34);
	});
});
