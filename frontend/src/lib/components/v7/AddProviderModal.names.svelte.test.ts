import { flushSync, mount, unmount } from 'svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('$lib/stores/providersV7', () => ({ loadHostGroups: vi.fn() }));

import AddProviderModal from './AddProviderModal.svelte';
import { providers } from '$lib/stores/providers';

let component: ReturnType<typeof mount> | null = null;

function press(label: string) {
	Array.from(document.body.querySelectorAll('button')).find((item) => item.textContent?.includes(label))?.click();
	flushSync();
}

/** Each box's name and the hint connected to it. */
function boxes() {
	return Array.from(document.body.querySelectorAll<HTMLInputElement>('input, select, textarea')).map((box) => [
		box.labels?.[0]?.textContent?.trim() ?? '',
		document.getElementById(box.getAttribute('aria-describedby') ?? '')?.textContent?.trim() ?? '',
	]);
}

function render() {
	providers.set([]);
	component = mount(AddProviderModal, { target: document.body, props: { onClose: vi.fn(), onSelectCloud: vi.fn() } });
	flushSync();
}

afterEach(() => {
	if (component) unmount(component);
	component = null;
	document.body.innerHTML = '';
});

describe('AddProviderModal by-address boxes', () => {
	it('are named by their labels and described by their hints: other provider', () => {
		render();
		press('Other provider by address');
		press('More options');
		expect(boxes()).toEqual([
			['Web address', 'Use the address exactly as your provider gives it.'],
			['API key', 'Stored on this computer only. Never shown again.'],
			['Connection type', ''],
			['Model names', 'Only needed when the provider does not list its models. One per line or comma-separated.'],
			['Name', ''],
		]);
	});

	it('are named by their labels and described by their hints: oMLX on another computer', () => {
		render();
		press('oMLX on');
		const found = boxes();
		expect(found.map(([name]) => name)).toEqual(['Computer address', 'Port', expect.stringMatching(/\S/), 'Name']);
		expect(found[1][1]).toBe('leave empty for default (8000)');
		expect(found[2][1]).not.toBe('');
	});
});
