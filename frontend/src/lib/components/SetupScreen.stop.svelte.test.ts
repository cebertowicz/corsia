import { flushSync, mount, tick, unmount } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import SetupScreen from './SetupScreen.svelte';
import { token, user } from '$lib/stores/auth';

vi.mock('$lib/ws', () => ({ connect: vi.fn() }));
vi.mock('$lib/ws/events', () => ({ on: vi.fn(() => () => undefined) }));
vi.mock('$lib/linkTargetResolver', () => ({ openExternalUrl: vi.fn(async () => undefined) }));

const STOP_FAILED = 'Couldn’t cancel the local model download. Try again.';
const json = (body: unknown) => new Response(JSON.stringify(body), { headers: { 'Content-Type': 'application/json' } });
let host: HTMLDivElement;
let component: ReturnType<typeof mount> | null = null;
let cancel: () => Promise<Response>;
let cancels: number;
let unreachable: boolean;
let local: Record<string, unknown>;

const settle = async () => { await vi.advanceTimersByTimeAsync(10); await tick(); };
const row = () => host.querySelector<HTMLElement>('section[aria-label="Local model"]')!;
function press(label: string) {
	const button = Array.from(row().querySelectorAll('button')).find((candidate) => candidate.textContent?.trim() === label);
	expect(button, row().textContent ?? '').toBeTruthy(); button!.click();
}
async function stopDownload() {
	row().querySelector<HTMLElement>('button[aria-label="Local model"]')!.click(); await settle();
	press('Stop download'); await settle();
}

beforeEach(async () => {
	vi.useFakeTimers(); cancels = 0; unreachable = false;
	local = { source: 'omlx', name: 'Local model', state: 'needs_setup', local_state: 'downloading', download_size: '30 GB', download_percent: 42 };
	token.set('setup-token'); user.set({ id: 'user', name: 'Ada' });
	vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
		const url = String(input);
		if (unreachable) throw new TypeError('Failed to fetch');
		if (url === '/api/providers/local/cancel') { cancels += 1; return cancel(); }
		if (url === '/api/setup/progress') return json({ setup_completed: false, step: 'models', local_ai: false, status: { local_eligible: true, work_folder: '~/CORSIA' } });
		if (url.startsWith('/api/providers/sources')) return json({ sources: [{ source: 'codex', name: 'Codex', state: 'ready' }, local] });
		if (url.startsWith('/api/models?')) return json({ models: [{ id: 'codex/vendor-default', litellm_model: 'codex/vendor-default', name: 'Vendor default', connection: 'codex', provider: 'codex', backend: 'api', status: 'ready', is_default: true, runs_on: [{ account_id: 'account-1', selected: true, status: 'ready' }] }] });
		if (url.startsWith('/api/corsia-agent')) return json({ target: { thread_id: 'corsia-thread' } });
		if (url === '/api/settings/network-servers') return json({ servers: [] });
		if (url.startsWith('/api/vendor-accounts')) return json({ accounts: [] });
		return json({ ok: true });
	}));
	host = document.createElement('div'); document.body.appendChild(host);
	component = mount(SetupScreen, { target: host, props: { resume: true, onExistingAccount: vi.fn(), onAccountCreated: vi.fn(), onFinished: vi.fn() } });
	flushSync(); await settle();
});
afterEach(async () => {
	if (component) await unmount(component);
	component = null; host.remove(); vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals(); token.set(null); user.set(null);
});

describe('SetupScreen stopping the local download', () => {
	it.each([
		['the service refuses', async () => new Response('{}', { status: 500 })],
		['the cancel gets no answer', async () => { throw new TypeError('Failed to fetch'); }],
		['nothing answers any more', async () => { unreachable = true; throw new TypeError('Failed to fetch'); }],
	])('says so on the row, which keeps downloading, when %s', async (_case, answer) => {
		cancel = answer;
		await stopDownload();
		expect(cancels).toBe(1);
		expect(row().querySelector('.detail.err')?.textContent).toBe(STOP_FAILED);
		expect(row().textContent).toContain('Downloading 42%');
		expect(row().querySelector('button[aria-label="Local model"]')?.getAttribute('aria-pressed')).toBe('true');

		// The switch still works: pressing it asks again.
		row().querySelector<HTMLElement>('button[aria-label="Local model"]')!.click(); await settle();
		expect(row().textContent).toContain('Stop downloading the local model?');
	});

	it('shows the reference the service logged the failure under, and offers a report', async () => {
		cancel = async () => new Response(JSON.stringify({ detail: 'Internal Server Error', reference: '7K3M9Q' }), { status: 500 });
		await stopDownload();
		expect(row().querySelector('.detail.err')?.textContent).toBe('Couldn’t cancel the local model download. Try again, or save a report.');
		expect(row().textContent).toContain('Reference: 7K3M9Q');
		expect(row().textContent).toContain('Save a report');
	});

	it('clears the failure when the person tries again and the download stops', async () => {
		cancel = async () => new Response('{}', { status: 500 });
		await stopDownload();
		cancel = async () => { local = { ...local, local_state: 'stopped' }; return json({ ok: true, cancelled: true }); };
		await stopDownload();
		expect(cancels).toBe(2);
		expect(row().textContent).not.toContain(STOP_FAILED);
		expect(row().textContent).not.toContain('Downloading');
	});
});
