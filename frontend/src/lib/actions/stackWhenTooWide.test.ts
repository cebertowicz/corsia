import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { stackWhenTooWide } from './stackWhenTooWide';

let resized = () => {};
let room = 500;
let needed = 400;
const disconnected = vi.fn();

beforeEach(() => {
	room = 500; needed = 400; disconnected.mockClear();
	vi.stubGlobal('ResizeObserver', class {
		constructor(callback: () => void) { resized = callback; }
		observe() {}
		disconnect() { disconnected(); }
	});
	vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => { callback(0); return 1; });
	vi.stubGlobal('cancelAnimationFrame', () => {});
	vi.stubGlobal('innerWidth', 1000);
});
afterEach(() => { document.body.replaceChildren(); vi.unstubAllGlobals(); });

/** A table that needs `needed` px as a table and always fits once stacked, in a parent `room` px wide. */
function mount() {
	const parent = document.createElement('div');
	const table = document.createElement('table');
	Object.defineProperty(parent, 'clientWidth', { get: () => room });
	Object.defineProperty(table, 'offsetWidth', { get: () => (table.classList.contains('stacked') ? room : Math.max(needed, room)) });
	parent.append(table);
	document.body.append(parent);
	return { table, action: stackWhenTooWide(table), stacked: () => table.classList.contains('stacked') };
}

it('stacks when the table stops fitting and shows the table again when it fits', () => {
	const { stacked } = mount();
	expect(stacked()).toBe(false);
	room = 398; resized();
	expect(stacked()).toBe(true);
	room = 399; resized();
	expect(stacked(), 'one pixel over is rounding').toBe(false);
});

it('measures again when the figures change at the same width', async () => {
	const { table, stacked } = mount();
	needed = 600; table.append(document.createElement('tbody')); await Promise.resolve();
	expect(stacked()).toBe(true);
	needed = 400; table.replaceChildren(); await Promise.resolve();
	expect(stacked()).toBe(false);
});

it('always stacks in a phone-sized window, and stops watching when destroyed', () => {
	vi.stubGlobal('innerWidth', 600);
	const { action, stacked } = mount();
	expect(stacked()).toBe(true);
	action.destroy?.();
	expect(disconnected).toHaveBeenCalledOnce();
});
