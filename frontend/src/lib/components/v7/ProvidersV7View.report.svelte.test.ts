import { flushSync, mount, unmount } from 'svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';

import ProvidersV7View from './ProvidersV7View.svelte';
import { hostGroupSnapshot } from '$lib/stores/providersV7';
import { token } from '$lib/stores/auth';

const SAID = 'CORSIA couldn’t save the report. Try again.';
type Tauri = Window & { __TAURI_INTERNALS__?: { invoke: (command: string) => Promise<unknown> } };
let component: ReturnType<typeof mount> | null = null;

afterEach(() => {
	if (component) unmount(component);
	component = null;
	document.body.innerHTML = '';
	vi.unstubAllGlobals();
	delete (window as Tauri).__TAURI_INTERNALS__;
	hostGroupSnapshot.set([]);
	token.set(null);
});

describe('Settings › Providers: a report that does not save', () => {
	it('says so on the row, again on a second failure, and no longer once it saves', async () => {
		token.set('test-token');
		let saves = false;
		const invoke = vi.fn(async () => { if (!saves) throw new Error('disk'); });
		(window as Tauri).__TAURI_INTERNALS__ = { invoke };
		vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
			const url = String(input);
			const body = url.includes('/providers/sources') ? { sources: [{ source: 'codex', name: 'Codex', state: 'not_installed' }] }
				: url.includes('/providers/cli/codex/install') ? { state: 'failed', reason: 'the installer stopped', ref: 'ref-1', path_shadowed_by: null }
				: url.includes('/setup/report') ? { text: 'details' }
				: { providers: [], servers: [], accounts: [], models: [] };
			return new Response(JSON.stringify(body), { headers: { 'Content-Type': 'application/json' } });
		}));
		component = mount(ProvidersV7View, { target: document.body });
		flushSync();

		const row = () => document.querySelector('[data-provider-card="codex"]') as HTMLElement;
		const press = (label: string) => {
			const button = [...row().querySelectorAll('button')].find((item) => item.textContent?.trim() === label);
			expect(button, row().textContent ?? '').toBeTruthy();
			button?.click();
		};
		const alert = () => row().querySelector('[role="alert"]');
		await vi.waitFor(() => expect(row()).not.toBeNull());
		press('Sign in');
		await vi.waitFor(() => expect(row().textContent).toContain('Save a report'));
		expect(alert()).toBeNull();

		press('Save a report');
		await vi.waitFor(() => expect(alert()?.textContent).toBe(SAID));
		const first = alert();
		press('Save a report');
		await vi.waitFor(() => {
			expect(alert()?.textContent).toBe(SAID);
			// A new element, so a screen reader hears the same words again.
			expect(alert()).not.toBe(first);
		});

		saves = true;
		press('Save a report');
		await vi.waitFor(() => expect(alert()).toBeNull());
		expect(invoke).toHaveBeenCalledTimes(3);
	});
});
