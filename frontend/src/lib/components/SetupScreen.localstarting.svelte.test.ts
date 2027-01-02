import { flushSync, mount, tick, unmount } from 'svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';

import SetupScreen from './SetupScreen.svelte';
import { token, user } from '$lib/stores/auth';

vi.mock('$lib/ws', () => ({ connect: vi.fn() }));
vi.mock('$lib/ws/events', () => ({ on: vi.fn(() => () => undefined) }));
vi.mock('$lib/linkTargetResolver', () => ({ openExternalUrl: vi.fn(async () => undefined) }));

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
let host: HTMLDivElement;
let component: ReturnType<typeof mount> | null = null;

async function settle() { await tick(); await new Promise((done) => setTimeout(done)); await tick(); }
function button(label: string) { return Array.from(host.querySelectorAll('button')).find((item) => item.textContent?.trim() === label); }
function fill(id: string, value: string) {
	const input = host.querySelector<HTMLInputElement>(`#${id}`)!;
	input.value = value;
	input.dispatchEvent(new Event('input', { bubbles: true }));
}

afterEach(async () => {
	if (component) await unmount(component);
	component = null; host?.remove(); vi.restoreAllMocks(); vi.unstubAllGlobals(); token.set(null); user.set(null);
});

describe('Local model row while setup is still getting it ready', () => {
	it('does not read Off when the account is made before the model is picked', async () => {
		let picked = () => {};
		const pick = new Promise<void>((done) => (picked = done));
		let started = false;
		vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
			const url = String(input), method = init?.method ?? 'GET';
			if (url === '/api/setup/status') return json({ apple_silicon: true, macos_supported: true, local_eligible: true, work_folder: '~/CORSIA' });
			if (url === '/api/setup/local-model') { await pick; return json({ state: 'picked', model: { name: 'Small model', repository: 'r', download_size_bytes: 5e9, download_size_gb: 5, context_window: 32000 }, message: null }); }
			if (url === '/api/setup/first-account') return json({ token: 't', user: { id: 'user', name: 'Ada' } });
			if (url === '/api/setup/local-download') return json({ code: 'setup_complete' }, 409);
			if (url === '/api/providers/local/setup' && method === 'POST') { started = true; return json({ ok: true }); }
			// CORSIA's own oMLX is registered so it can be asked for a model, and is not answering yet.
			if (url.startsWith('/api/providers/sources')) return json({ sources: [{ source: 'omlx', name: 'Local model', corsia_omlx: true, ...(started
				? { state: 'needs_setup', local_state: 'starting' }
				: { state: 'needs_setup', reason_code: 'not_running', local_state: 'stopped' }) }] });
			if (url.startsWith('/api/models')) return json({ models: [] });
			if (url.includes('/cli/')) return json({ state: 'running', reason: null, ref: null, path_shadowed_by: null });
			return json({});
		}));
		host = document.createElement('div'); document.body.appendChild(host);
		component = mount(SetupScreen, { target: host, props: { onExistingAccount: vi.fn(), onAccountCreated: vi.fn(), onFinished: vi.fn() } });
		flushSync();

		await settle(); button('Continue')?.click(); await settle();
		fill('setup-name', 'Ada'); fill('setup-username', 'ada'); fill('setup-password', 'password1'); fill('setup-confirm-password', 'password1');
		await settle(); button('Continue')?.click(); await settle(); await settle();
		// Your subscriptions, then on to Providers & models.
		button('Both')?.click(); await settle(); await settle();

		const row = () => host.querySelector('section.item[aria-label="Local model"]') as HTMLElement;
		expect(row(), host.textContent ?? '').not.toBeNull();
		expect(row().textContent).toContain('Getting the local model ready…');
		expect(row().textContent).not.toContain('Off');
		expect(row().querySelector('button[aria-pressed]')).toBeNull();

		picked(); await settle(); await settle(); await settle();
		expect(row().textContent).toContain('Starting the local model…');
	});

	it('still reads Off while a turned-off model is being switched back on', async () => {
		let requested = false;
		vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
			const url = String(input), method = init?.method ?? 'GET';
			if (url === '/api/setup/progress' && method === 'GET') return json({ setup_completed: false, status: { local_eligible: true, local_started: true, work_folder: '~/CORSIA' } });
			if (url === '/api/providers/local/setup' && method === 'POST') { requested = true; return new Promise<Response>(() => {}); }
			if (url.startsWith('/api/providers/sources')) return json({ sources: [{ source: 'omlx', name: 'Local model', corsia_omlx: true, state: 'needs_setup', reason_code: 'not_running', local_state: 'stopped' }] });
			if (url.startsWith('/api/models')) return json({ models: [] });
			if (url.includes('/cli/')) return json({ state: 'running', reason: null, ref: null, path_shadowed_by: null });
			return json({});
		}));
		token.set(crypto.randomUUID());
		host = document.createElement('div'); document.body.appendChild(host);
		component = mount(SetupScreen, { target: host, props: { onExistingAccount: vi.fn(), onAccountCreated: vi.fn(), onFinished: vi.fn(), resume: true } });
		flushSync();
		await settle(); await settle();

		const row = () => host.querySelector('section.item[aria-label="Local model"]') as HTMLElement;
		const toggle = () => row().querySelector<HTMLElement>('button[aria-pressed]');
		expect(row().textContent).toContain('Local model · Off');
		toggle()!.click(); await settle();

		expect(requested).toBe(true);
		expect(row().textContent).toContain('Local model · Off');
		expect(toggle()).not.toBeNull();
		expect(host.textContent).toContain('Turn on the local model');
		expect(host.textContent).not.toContain('finishes downloading');
	});

	it('keeps a failed start on the row, never Off, through Retry, and forgets it once the model works', async () => {
		let answer: () => Promise<Response> = async () => { throw new TypeError('Failed to fetch'); };
		let ready = false;
		vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
			const url = String(input), method = init?.method ?? 'GET';
			if (url === '/api/setup/progress' && method === 'GET') return json({ setup_completed: false, status: { local_eligible: true, local_started: true, work_folder: '~/CORSIA' } });
			if (url === '/api/providers/local/setup' && method === 'POST') return answer();
			if (url.startsWith('/api/providers/sources')) return json({ sources: [{ source: 'codex', name: 'Codex', state: 'ready' }, { source: 'omlx', name: 'Local model', corsia_omlx: true, ...(ready
				? { state: 'ready', local_state: 'stopped' }
				: { state: 'needs_setup', reason_code: 'not_running', local_state: 'stopped' }) }] });
			if (url.startsWith('/api/models')) return json({ models: [...(ready ? [{ id: 'omlx/local', litellm_model: 'omlx/local', name: 'Local', connection: 'omlx', status: 'ready' }] : []),
				{ id: 'codex/vendor-default', litellm_model: 'codex/vendor-default', name: 'Vendor default', connection: 'codex', provider: 'codex', backend: 'api', status: 'ready', is_default: true, runs_on: [{ account_id: 'account-1', selected: true, status: 'ready' }] }] });
			if (url.startsWith('/api/corsia-agent')) return json({ target: { thread_id: 'corsia-thread' } });
			if (url === '/api/settings/network-servers') return json({ servers: [{ id: 'local', provider: 'omlx', status: 'ready' }] });
			if (url.includes('/cli/')) return json({ state: 'running', reason: null, ref: null, path_shadowed_by: null });
			return json({ ok: true });
		}));
		token.set(crypto.randomUUID());
		host = document.createElement('div'); document.body.appendChild(host);
		component = mount(SetupScreen, { target: host, props: { onExistingAccount: vi.fn(), onAccountCreated: vi.fn(), onFinished: vi.fn(), resume: true } });
		flushSync();
		await settle(); await settle();

		const row = () => host.querySelector('section.item[aria-label="Local model"]') as HTMLElement;
		const toggle = () => row().querySelector<HTMLElement>('button[aria-pressed]');
		const failed = () => {
			expect(button('Retry'), row().textContent ?? '').toBeTruthy();
			expect(row().textContent).not.toContain('Off');
			expect(toggle()).toBeNull();
		};
		toggle()!.click(); await settle(); await settle();
		failed();

		// Retry is under way: the row that said why never falls back to Off.
		let refuse = () => {};
		answer = () => new Promise<Response>((_done, reject) => (refuse = () => reject(new TypeError('Failed to fetch'))));
		button('Retry')!.click(); await settle();
		expect(row().textContent).toContain('Getting the local model ready…');
		expect(row().textContent).not.toContain('Off');
		refuse(); await settle(); await settle();
		failed();

		// It came up by itself later, then was turned off in another window: that is Off, not the old failure.
		ready = true;
		window.dispatchEvent(new Event('focus'));
		await vi.waitFor(() => expect(row().textContent).toContain('Ready'));
		ready = false;
		window.dispatchEvent(new Event('focus'));
		await vi.waitFor(() => expect(row().textContent).toContain('Local model · Off'));
		expect(button('Retry')).toBeUndefined();
	});
});
