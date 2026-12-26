import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { focusTrap } from './focusTrap';
import { keyboardScroll } from './keyboardScroll';

let resized: () => void;
let disconnected: ReturnType<typeof vi.fn<() => void>>;
let action: { update(label: string): void; destroy(): void } | null = null;

beforeEach(() => {
	disconnected = vi.fn<() => void>();
	vi.stubGlobal('ResizeObserver', class {
		constructor(callback: () => void) { resized = callback; }
		observe() {}
		disconnect() { disconnected(); }
	});
});
afterEach(() => {
	action?.destroy();
	action = null;
	document.body.replaceChildren();
	vi.unstubAllGlobals();
});

function size(node: HTMLElement, content: number, shown: number) {
	Object.defineProperty(node, 'scrollHeight', { value: content, configurable: true });
	Object.defineProperty(node, 'clientHeight', { value: shown, configurable: true });
}
function scroller(content: number, shown: number) {
	const node = document.createElement('div');
	size(node, content, shown);
	document.body.append(node);
	action = keyboardScroll(node, 'Script approval');
	return node;
}

describe('keyboardScroll', () => {
	it('gives a scroller with more than it shows a named Tab stop', () => {
		const node = scroller(1800, 600);
		expect(node.tabIndex).toBe(0);
		expect(node.getAttribute('role')).toBe('region');
		expect(node.getAttribute('aria-label')).toBe('Script approval');
	});

	it('adds nothing when everything fits', () => {
		const node = scroller(120, 120);
		for (const name of ['tabindex', 'role', 'aria-label']) expect(node.hasAttribute(name)).toBe(false);
	});

	it('follows the content as it outgrows the scroller and fits again', () => {
		const node = scroller(120, 120);
		size(node, 1800, 600); resized();
		expect(node.tabIndex).toBe(0);
		size(node, 120, 120); resized();
		expect(node.hasAttribute('tabindex')).toBe(false);
	});

	it('keeps the stop while it holds focus, so shrinking content never drops the person out', () => {
		const node = scroller(1800, 600);
		node.focus();
		size(node, 120, 120); resized();
		expect(document.activeElement).toBe(node);
		expect(node.hasAttribute('tabindex')).toBe(true);
		node.blur();
		expect(node.hasAttribute('tabindex')).toBe(false);
	});

	it('is a stop the focus trap includes: Tab from the only button is left to the browser', () => {
		const panel = document.createElement('div');
		const done = document.createElement('button');
		const node = document.createElement('div');
		size(node, 1800, 600);
		panel.append(done, node);
		document.body.append(panel);
		const trap = focusTrap(panel, { autoFocus: false });
		action = keyboardScroll(node, 'Script approval');
		done.focus();
		const tab = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true });
		done.dispatchEvent(tab);
		expect(tab.defaultPrevented).toBe(false);
		trap.destroy();
	});

	it('stops watching when the scroller goes', () => {
		scroller(1800, 600);
		action?.destroy();
		action = null;
		expect(disconnected).toHaveBeenCalledOnce();
	});
});
