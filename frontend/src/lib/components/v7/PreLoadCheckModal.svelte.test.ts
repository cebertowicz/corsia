import { flushSync, mount, unmount } from 'svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';
import PreLoadCheckModal from './PreLoadCheckModal.svelte';

let component: ReturnType<typeof mount> | null = null;
const onConfirm = vi.fn();
const onCancel = vi.fn();

afterEach(async () => {
	if (component) await unmount(component);
	component = null;
	document.body.innerHTML = '';
	vi.clearAllMocks();
});

function render(props: { estimatedGb: number; freeGb: number; afterLoadGb: number; safeReserveGb: number; warning: string }) {
	component = mount(PreLoadCheckModal, { target: document.body, props: { modelName: 'Big model', onConfirm, onCancel, ...props } });
	flushSync();
	return document.body.textContent ?? '';
}

/** Presses Enter on a button as a browser does: the key event first, then the button's own click unless a handler prevented it. */
function pressEnterOn(name: string) {
	const button = [...document.querySelectorAll('button')].find((b) => (b.getAttribute('aria-label') ?? b.textContent?.trim()) === name)!;
	button.focus();
	expect(document.activeElement).toBe(button);
	if (button.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }))) button.click();
}

describe('PreLoadCheckModal', () => {
	it.each([
		{ name: 'Cancel', confirmed: 0, cancelled: 1 },
		{ name: 'Close', confirmed: 0, cancelled: 1 },
		{ name: 'Load anyway', confirmed: 1, cancelled: 0 },
	])('does only what $name says when Enter is pressed on it', ({ name, confirmed, cancelled }) => {
		render({ estimatedGb: 20, freeGb: 30, afterLoadGb: 10, safeReserveGb: 16, warning: 'Low.' });
		pressEnterOn(name);
		expect(onConfirm).toHaveBeenCalledTimes(confirmed);
		expect(onCancel).toHaveBeenCalledTimes(cancelled);
	});

	it('is "Tight on memory" while the load still fits, with the real safe reserve', () => {
		const text = render({ estimatedGb: 20, freeGb: 30, afterLoadGb: 10, safeReserveGb: 16, warning: 'Loading would leave 10.0 GB of memory free (below the 16 GB safe reserve).' });
		expect(text).toContain('Tight on memory');
		expect(text).toContain('16 GB safe reserve');
		expect(text).toContain('close to the limit');
	});

	it('is "Not enough memory" when the load exceeds what is free, so the title agrees with the warning', () => {
		const text = render({ estimatedGb: 174, freeGb: 123, afterLoadGb: -51, safeReserveGb: 16, warning: 'Loading would need 51.0 GB more memory than is free.' });
		expect(text).toContain('Not enough memory');
		expect(text).not.toContain('Tight on memory');
		expect(text).toContain('need more memory than is free');
		expect(text).toContain('51.0 GB more memory');
	});

	it('says the swap-or-kill consequence once, in memory terms', () => {
		const text = render({ estimatedGb: 174, freeGb: 123, afterLoadGb: -51, safeReserveGb: 16, warning: 'Loading would need 51.0 GB more memory than is free.' }).replace(/\s+/g, ' ');
		expect(text.match(/swap or kill/g)).toHaveLength(1);
		expect(text).toContain('Unload other models to free memory');
	});
});
