import { flushSync, mount, unmount } from 'svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('$lib/stores/networkServers', () => ({
	addNetworkServer: vi.fn(),
	parseModelIds: vi.fn(() => []),
}));
vi.mock('$lib/stores/providersV7', () => ({ loadHostGroups: vi.fn() }));

import AddProviderModal from './AddProviderModal.svelte';
import { providers } from '$lib/stores/providers';
import { token } from '$lib/stores/auth';

let host: HTMLDivElement;
let component: ReturnType<typeof mount> | null = null;

function button(label: string) {
	return Array.from(document.body.querySelectorAll('button')).find((candidate) => candidate.textContent?.includes(label)) as HTMLButtonElement;
}

function stubLocalRow(row: Record<string, unknown>) {
	token.set('tok');
	vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ sources: [{ source: 'omlx', name: 'Local model', state: 'needs_setup', ...row }] }) })));
}

function render() {
	providers.set([]);
	host = document.createElement('div');
	document.body.appendChild(host);
	component = mount(AddProviderModal, { target: host, props: { onClose: vi.fn(), onSelectCloud: vi.fn() } });
	flushSync();
}

afterEach(() => {
	if (component) unmount(component);
	component = null;
	host?.remove();
	vi.restoreAllMocks();
	vi.unstubAllGlobals();
	token.set(null);
});

describe('AddProviderModal accessible name', () => {
	it('is the heading it shows, on each of its screens', () => {
		render();
		const dialog = document.body.querySelector('[role="dialog"]')!;
		expect(dialog.getAttribute('aria-label')).toBe('Add provider');
		button('Other provider by address').click();
		flushSync();
		expect(dialog.getAttribute('aria-label')).toBe('Other provider by address');
		expect(dialog.querySelector('.title')?.textContent?.trim()).toBe('Other provider by address');
	});
});

describe('AddProviderModal web-address copy', () => {
	it('uses web-address wording for endpoint validation and keyless setup', () => {
		render();
		button('Other provider by address').click();
		flushSync();

		expect(document.body.querySelector('input[placeholder="(leave empty when the web address needs no key)"]')).toBeTruthy();
		const address = document.body.querySelector<HTMLInputElement>('input[placeholder="https://host.example.com/compatible-mode/v1"]')!;
		address.value = 'not-a-web-address';
		address.dispatchEvent(new Event('input', { bubbles: true }));
		flushSync();
		button('Test & add').click();
		flushSync();
		expect(document.body.textContent).toContain('Enter the full web address, including https://');
	});
});

describe('AddProviderModal remote oMLX wording', () => {
	it('says another Mac on a Mac', async () => {
		stubLocalRow({ eligible: true });
		render();
		await new Promise((resolve) => setTimeout(resolve, 20)); flushSync();
		expect(button('oMLX on another Mac')).toBeTruthy();
		expect(document.body.textContent).not.toContain('oMLX on a Mac');
	});

	it('says a Mac on a server that is not macOS, and keeps the provider', async () => {
		stubLocalRow({ eligible: false, never_local: true });
		render();
		await vi.waitFor(() => expect(button('oMLX on a Mac')).toBeTruthy());
		expect(document.body.textContent).toContain('Use the local models oMLX runs on a Mac');
		expect(document.body.textContent).not.toContain('another Mac');
		button('oMLX on a Mac').click();
		flushSync();
		expect(document.body.textContent).toContain('Add the local models oMLX already runs on a Mac.');
	});
});

describe('AddProviderModal oMLX on another Mac key', () => {
	async function openRemote() {
		stubLocalRow({ eligible: true });
		render();
		await vi.waitFor(() => expect(button('oMLX on another Mac')).toBeTruthy());
		button('oMLX on another Mac').click();
		flushSync();
	}

	function type(selector: string, value: string) {
		const input = document.body.querySelector<HTMLInputElement>(selector)!;
		input.value = value;
		input.dispatchEvent(new Event('input', { bubbles: true }));
		flushSync();
	}

	it('sends the typed key with the address, port and name', async () => {
		const { addNetworkServer } = await import('$lib/stores/networkServers');
		vi.mocked(addNetworkServer).mockResolvedValue({ ok: true, server_id: 's1' });
		await openRemote();
		type('input[placeholder="100.64.1.5  ·  macbook-m4.local"]', 'macbook-m4.local');
		type('input[placeholder="(leave empty when oMLX needs no key)"]', '  throwaway-value  ');
		button('Test & add').click();
		await vi.waitFor(() => expect(addNetworkServer).toHaveBeenCalled());
		expect(vi.mocked(addNetworkServer).mock.calls.at(-1)).toEqual(['macbook-m4.local', 'macbook-m4.local', 8000, { api_key: 'throwaway-value' }]);
	});

	it('adds a keyless server exactly as before', async () => {
		const { addNetworkServer } = await import('$lib/stores/networkServers');
		vi.mocked(addNetworkServer).mockClear();
		vi.mocked(addNetworkServer).mockResolvedValue({ ok: true, server_id: 's2' });
		await openRemote();
		type('input[placeholder="100.64.1.5  ·  macbook-m4.local"]', 'macbook-m4.local');
		button('Test & add').click();
		await vi.waitFor(() => expect(addNetworkServer).toHaveBeenCalled());
		expect(vi.mocked(addNetworkServer).mock.calls.at(-1)).toEqual(['macbook-m4.local', 'macbook-m4.local', 8000, undefined]);
	});

	it('keeps the form and shows the reason when the server refuses the key', async () => {
		const { addNetworkServer } = await import('$lib/stores/networkServers');
		vi.mocked(addNetworkServer).mockResolvedValue({ ok: false, message: 'http://macbook-m4.local:8000/health returned HTTP 401' });
		await openRemote();
		type('input[placeholder="100.64.1.5  ·  macbook-m4.local"]', 'macbook-m4.local');
		type('input[placeholder="(leave empty when oMLX needs no key)"]', 'wrong');
		button('Test & add').click();
		await vi.waitFor(() => expect(document.body.textContent).toContain('returned HTTP 401'));
		expect(document.body.querySelector<HTMLInputElement>('input[placeholder="100.64.1.5  ·  macbook-m4.local"]')!.value).toBe('macbook-m4.local');
	});

	it('names the key input and ties its hint to it', async () => {
		await openRemote();
		const input = document.body.querySelector<HTMLInputElement>('input[type="password"]')!;
		const label = document.body.querySelector<HTMLLabelElement>(`label[for="${input.id}"]`);
		expect(label?.textContent).toContain('API key');
		const hint = document.getElementById(input.getAttribute('aria-describedby') ?? '');
		expect(hint?.textContent).toContain('Kept by CORSIA on this computer.');
	});
});
