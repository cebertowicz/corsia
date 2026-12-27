import { flushSync, mount, tick, unmount } from 'svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';

import ProviderModelsBody from './ProviderModelsBody.svelte';
import { token } from '$lib/stores/auth';
import type { HostProvider } from '$lib/stores/providersV7';

let component: ReturnType<typeof mount> | null = null;

afterEach(() => {
	if (component) unmount(component);
	component = null;
	document.body.innerHTML = '';
	vi.unstubAllGlobals();
	token.set(null);
});

async function openDetails(corsia_omlx: boolean) {
	const model = { id: 'one', model_id: 'one', display_name: 'one', size_bytes: 1024 ** 3 };
	const provider = {
		name: 'omlx', label: 'oMLX', type: 'network', statusDot: 'online', subline: 'Local',
		raw: { name: 'omlx', label: 'oMLX', type: 'network' },
		server: {
			id: 'local-test', provider: 'omlx', kind: 'managed', source: 'manual', corsia_omlx, on_this_mac: true,
			status: 'online', instance_name: 'Local', endpoints: [], mgmt_base: 'http://127.0.0.1:5100/admin/api',
		},
	} as unknown as HostProvider;
	token.set('test-token');
	vi.stubGlobal('fetch', vi.fn(async (url: string) => {
		if (url.includes('/network-servers/local-test/models')) return { ok: true, json: async () => ({ loaded: [], available: [model] }) };
		if (url.includes('/providers/local/downloads')) return { ok: true, json: async () => [] };
		if (url.includes('/providers/sources')) return { ok: true, json: async () => ({ sources: [] }) };
		return { ok: true, json: async () => ({}) };
	}));
	component = mount(ProviderModelsBody, { target: document.body, props: { provider, isLocal: true } });
	flushSync();
	const info = await vi.waitFor(() => {
		const button = document.querySelector<HTMLButtonElement>('.mr button[aria-label="Info"]');
		if (!button) throw new Error('no details button yet');
		return button;
	});
	info.click();
	flushSync();
	await tick();
	expect(document.body.textContent).toContain('Model id');
}

describe('where a local model’s sampling is set', () => {
	it("says it without a link on CORSIA's own server: its settings page asks for a key the person isn't shown", async () => {
		await openDetails(true);
		expect(document.body.textContent).toContain('Sampling is set in oMLX.');
		expect(document.querySelector('a[href*="/admin"]')).toBeNull();
	});

	it("links a person's own server to its settings page", async () => {
		await openDetails(false);
		const link = document.querySelector('a[href="http://127.0.0.1:5100/admin"]');
		expect(link?.textContent).toBe('Sampling is set in oMLX');
	});
});
