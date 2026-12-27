import { afterEach, describe, expect, it } from 'vitest';
import { focusTrap } from './focusTrap';
import { keyboardScroll } from './keyboardScroll';

let action: { update(label: string): void; destroy(): void } | null = null;

afterEach(() => {
	action?.destroy();
	action = null;
	document.body.replaceChildren();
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
function press(key: string, target: HTMLElement = document.body) {
	const event = new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true });
	target.dispatchEvent(event);
	return event;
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
		press('Tab');
		for (const name of ['tabindex', 'role', 'aria-label']) expect(node.hasAttribute(name)).toBe(false);
	});

	it('has the stop by the time Tab moves focus when the content outgrew a scroller that kept its height, and drops it once it fits again', () => {
		const node = scroller(600, 600);
		size(node, 1800, 600);
		press('Tab');
		expect(node.tabIndex).toBe(0);
		size(node, 600, 600);
		press('Tab');
		expect(node.hasAttribute('tabindex')).toBe(false);
	});

	it('keeps the stop while it holds focus, so shrinking content never drops the person out', () => {
		const node = scroller(1800, 600);
		node.focus();
		size(node, 120, 120);
		press('Tab', node);
		expect(document.activeElement).toBe(node);
		expect(node.hasAttribute('tabindex')).toBe(true);
		node.blur();
		expect(node.hasAttribute('tabindex')).toBe(false);
	});

	it('is a stop the focus trap includes, even when the content grew since the last press: Tab from the only button is left to the browser', () => {
		const panel = document.createElement('div');
		const done = document.createElement('button');
		const node = document.createElement('div');
		size(node, 600, 600);
		panel.append(done, node);
		document.body.append(panel);
		const trap = focusTrap(panel, { autoFocus: false });
		action = keyboardScroll(node, 'Script approval');
		done.focus();
		expect(press('Tab', done).defaultPrevented).toBe(true);
		size(node, 1800, 600);
		expect(press('Tab', done).defaultPrevented).toBe(false);
		trap.destroy();
	});

	it('stops checking when the scroller goes', () => {
		const node = scroller(600, 600);
		action?.destroy();
		action = null;
		size(node, 1800, 600);
		press('Tab');
		expect(node.hasAttribute('tabindex')).toBe(false);
	});
});
