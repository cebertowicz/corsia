import { afterEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { writable } from 'svelte/store';

const changeOmlxServerKey = vi.fn(async (_id: string, _change: unknown) => ({ ok: true, status: 'online' }));
vi.mock('$lib/stores/networkServers', () => ({
	removeNetworkServer: vi.fn(),
	testNetworkServer: vi.fn(),
	changeOmlxServerKey: (id: string, change: unknown) => changeOmlxServerKey(id, change),
}));
vi.mock('$lib/stores/providersV7', () => ({
	hostGroups: writable([]),
	loadHostGroups: vi.fn(async () => {}),
	providerEnabled: () => true,
}));

import ProviderRow from './ProviderRow.svelte';
import ProviderSettingsModal from './ProviderSettingsModal.svelte';
import type { ProviderEntry } from '$lib/stores/providers';

type Overrides = Record<string, unknown>;
const omlx = (overrides: Overrides = {}) => ({
	name: 'omlx', label: 'oMLX', type: 'network' as const,
	statusDot: 'idle' as const, subline: 'studio.local', raw: { name: 'omlx', label: 'oMLX' } as ProviderEntry,
	server: {
		id: 'ns-studio', provider: 'omlx', instance_id: 'studio.local:5200', instance_name: 'Studio',
		kind: 'managed' as const, port: 5200, status: 'offline' as const, source: 'manual' as const,
		latency_ms: null, memory_total_mb: null, memory_used_mb: null, gpu_info: null,
		endpoints: [], active_host: null, api_base: null, mgmt_base: null, has_key: false, ...overrides,
	},
});

let component: ReturnType<typeof mount> | null = null;
afterEach(() => {
	if (component) unmount(component);
	component = null;
	document.body.innerHTML = '';
	changeOmlxServerKey.mockClear();
});

function row(overrides: Overrides, onKey = vi.fn()) {
	component = mount(ProviderRow, { target: document.body, props: { provider: omlx(overrides) as never, onKey } });
	flushSync();
	return onKey;
}
const status = () => document.querySelector('.discovery-warning')?.textContent?.replace(/\s+/g, ' ').trim();

describe('the row names a key problem', () => {
	it('says a key is needed and opens the key place from its action', () => {
		const onKey = row({ key_problem: 'needed' });
		expect(status()).toBe('oMLX needs an API key. Add key');
		(document.querySelector('.warning-action') as HTMLButtonElement).click();
		expect(onKey).toHaveBeenCalledOnce();
	});

	it('says the saved key was refused and offers to replace it', () => {
		row({ key_problem: 'refused', has_key: true });
		expect(status()).toBe('Couldn’t sign in with the saved API key. Replace key');
	});

	it('shows no key line for an unreachable server or a healthy one', () => {
		row({ key_problem: null });
		expect(document.querySelector('.discovery-warning')).toBeNull();
	});
});

describe('the gear key field for oMLX on another computer', () => {
	function gear(overrides: Overrides = {}) {
		component = mount(ProviderSettingsModal, {
			target: document.body, props: { provider: omlx(overrides) as never, initialTab: 'advanced', onClose: vi.fn() },
		});
		flushSync();
	}
	const input = () => document.getElementById('omlx-server-key') as HTMLInputElement;
	const button = (label: string) => [...document.querySelectorAll('button')].find(b => b.textContent?.trim() === label) as HTMLButtonElement | undefined;

	it('uses the add form words and says nothing about a saved key when there is none', () => {
		gear();
		expect(document.body.textContent).toContain('Stored on this computer only. Never shown again.');
		expect(input().placeholder).toBe('(leave empty when oMLX needs no key)');
		expect(button('Remove key')).toBeUndefined();
	});

	it('shows that a key is saved without revealing it, and can replace or remove it', async () => {
		gear({ has_key: true, masked_key: '…0001' });
		expect(input().placeholder).toBe('••••••••  (saved; replace)');
		expect(input().value).toBe('');
		input().value = 'new-key-123456';
		input().dispatchEvent(new Event('input', { bubbles: true }));
		flushSync();
		button('Save')!.click();
		await vi.waitFor(() => expect(changeOmlxServerKey).toHaveBeenCalledWith('ns-studio', { api_key: 'new-key-123456' }));
		await vi.waitFor(() => expect(button('Remove key')!.disabled).toBe(false));
		button('Remove key')!.click();
		await vi.waitFor(() => expect(changeOmlxServerKey).toHaveBeenCalledWith('ns-studio', { clear_key: true }));
	});

	it('shows the server reason when saving is refused', async () => {
		changeOmlxServerKey.mockResolvedValueOnce({ ok: false, message: 'Couldn’t sign in with that API key. Check the key and try again.' } as never);
		gear();
		input().value = 'bad-key-123456';
		input().dispatchEvent(new Event('input', { bubbles: true }));
		flushSync();
		button('Save')!.click();
		await vi.waitFor(() => expect(document.body.textContent).toContain('Couldn’t sign in with that API key.'));
	});

	it('does not call a refused key “unreachable” in the flags panel', () => {
		const fetched = vi.fn(async () => new Response('{}', { status: 503 }));
		vi.stubGlobal('fetch', fetched);
		gear({ key_problem: 'needed' });
		expect(document.body.textContent).not.toContain('unreachable');
		expect(fetched).not.toHaveBeenCalled();
		vi.unstubAllGlobals();
	});

	it('has no key field for CORSIA’s own oMLX', () => {
		gear({ corsia_omlx: true });
		expect(input()).toBeNull();
	});
});
