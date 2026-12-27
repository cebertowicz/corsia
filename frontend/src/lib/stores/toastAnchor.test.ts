import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createToastAnchorStore } from './toastAnchor';

class ResizeObserverMock {
	static instances: ResizeObserverMock[] = [];
	private readonly callback: ResizeObserverCallback;

	constructor(callback: ResizeObserverCallback) {
		this.callback = callback;
		ResizeObserverMock.instances.push(this);
	}

	observe = vi.fn();
	disconnect = vi.fn();

	trigger() {
		this.callback([], this as unknown as ResizeObserver);
	}
}

function column(rect: { left: number; right: number }): HTMLElement {
	const node = document.createElement('div');
	document.body.append(node);
	vi.spyOn(node, 'getBoundingClientRect').mockImplementation(
		() => ({ ...rect, width: rect.right - rect.left }) as DOMRect,
	);
	return node;
}

describe('toast anchor', () => {
	beforeEach(() => {
		ResizeObserverMock.instances = [];
		vi.stubGlobal('ResizeObserver', ResizeObserverMock);
		Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1440 });
	});

	afterEach(() => {
		document.body.replaceChildren();
		vi.unstubAllGlobals();
	});

	it('centres on the window until a column registers', () => {
		const anchor = createToastAnchorStore();
		expect(get(anchor)).toBeNull();
	});

	it('publishes the centre and width of the registered column', () => {
		const anchor = createToastAnchorStore();
		anchor.register(column({ left: 280, right: 1440 }));
		expect(get(anchor)).toEqual({ x: 860, width: 1160 });
	});

	it('lets the chat column take over from the main area and hand back', () => {
		const anchor = createToastAnchorStore();
		const main = anchor.register(column({ left: 280, right: 1440 }));
		const chat = anchor.register(column({ left: 280, right: 912 }));
		expect(get(anchor)).toEqual({ x: 596, width: 632 });

		chat.destroy();
		expect(get(anchor)).toEqual({ x: 860, width: 1160 });
		main.destroy();
		expect(get(anchor)).toBeNull();
	});

	it('keeps the chat column when the main area around it registers after it, as both do on a first load', () => {
		const anchor = createToastAnchorStore();
		const main = column({ left: 280, right: 1440 });
		const chat = column({ left: 280, right: 912 });
		main.append(chat);
		const chatSurface = anchor.register(chat);
		anchor.register(main);
		expect(get(anchor)).toEqual({ x: 596, width: 632 });

		chatSurface.destroy();
		expect(get(anchor)).toEqual({ x: 860, width: 1160 });
	});

	it('centres on the part of a column that an overlaid panel leaves showing, and back when it goes', () => {
		Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1280 });
		const anchor = createToastAnchorStore();
		// The panel still sits beside the column when the shell first says how much will show, and then
		// moves over it. The column is back at its old width by the next frame, so nothing re-measures.
		const node = column({ left: 280, right: 968 });
		const main = anchor.register(node, 688);
		expect(get(anchor)).toEqual({ x: 624, width: 688 });
		vi.mocked(node.getBoundingClientRect).mockImplementation(
			() => ({ left: 280, right: 1280, width: 1000 }) as DOMRect,
		);
		main.update(688);
		expect(get(anchor)).toEqual({ x: 624, width: 688 });

		main.update(1000);
		expect(get(anchor)).toEqual({ x: 780, width: 1000 });
	});

	it('follows a column that resizes', () => {
		const anchor = createToastAnchorStore();
		const node = column({ left: 280, right: 1440 });
		anchor.register(node);

		vi.mocked(node.getBoundingClientRect).mockImplementation(
			() => ({ left: 0, right: 1440, width: 1440 }) as DOMRect,
		);
		ResizeObserverMock.instances[0].trigger();
		expect(get(anchor)).toEqual({ x: 720, width: 1440 });
	});

	it('re-measures when an ancestor that slides the column settles, not for unrelated nodes', () => {
		const anchor = createToastAnchorStore();
		const ancestor = document.createElement('div');
		const node = column({ left: 280, right: 1440 });
		ancestor.append(node);
		document.body.append(ancestor);
		const stranger = document.createElement('div');
		document.body.append(stranger);
		anchor.register(node);

		vi.mocked(node.getBoundingClientRect).mockImplementation(
			() => ({ left: 300, right: 1440, width: 1140 }) as DOMRect,
		);
		stranger.dispatchEvent(new Event('transitionend', { bubbles: true }));
		expect(get(anchor)).toEqual({ x: 860, width: 1160 });
		ancestor.dispatchEvent(new Event('transitionend', { bubbles: true }));
		expect(get(anchor)).toEqual({ x: 870, width: 1140 });
	});

	it('clamps a column that is partly off screen to the viewport', () => {
		const anchor = createToastAnchorStore();
		anchor.register(column({ left: 300, right: 1740 }));
		expect(get(anchor)).toEqual({ x: 870, width: 1140 });
	});

	it('ignores a column with no visible width', () => {
		const anchor = createToastAnchorStore();
		anchor.register(column({ left: 1440, right: 1700 }));
		expect(get(anchor)).toBeNull();
	});

	it('centres on the window when a drawer leaves only a sliver of the column on screen', () => {
		Object.defineProperty(window, 'innerWidth', { configurable: true, value: 393 });
		const anchor = createToastAnchorStore();
		// Pane open on a phone: the main column slides left and 31px of it stays visible.
		anchor.register(column({ left: -331, right: 31 }));
		expect(get(anchor)).toBeNull();
		// The nav drawer open: the column slides right and 59px of it stays visible.
		anchor.register(column({ left: 334, right: 727 }));
		expect(get(anchor)).toBeNull();
	});

	it('hands back to the main area when the chat column is too narrow to hold a toast', () => {
		const anchor = createToastAnchorStore();
		anchor.register(column({ left: 280, right: 1440 }));
		anchor.register(column({ left: 1380, right: 1440 }));
		expect(get(anchor)).toEqual({ x: 860, width: 1160 });
	});
});
