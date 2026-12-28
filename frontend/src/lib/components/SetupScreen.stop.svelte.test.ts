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
let modelsFail: boolean;
let codexState: string;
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
	vi.useFakeTimers(); cancels = 0; unreachable = false; modelsFail = false; codexState = 'ready';
	local = { source: 'omlx', name: 'Local model', state: 'needs_setup', local_state: 'downloading', download_size: '30 GB', download_percent: 42 };
	token.set('setup-token'); user.set({ id: 'user', name: 'Ada' });
	vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
		const url = String(input);
		if (unreachable) throw new TypeError('Failed to fetch');
		if (url === '/api/providers/local/cancel') { cancels += 1; return cancel(); }
		if (url === '/api/setup/progress') return json({ setup_completed: false, step: 'models', local_ai: false, status: { local_eligible: true, work_folder: '~/CORSIA' } });
		if (url.startsWith('/api/providers/sources')) return json({ sources: [{ source: 'codex', name: 'Codex', state: codexState }, local] });
		if (url.startsWith('/api/models?') && modelsFail) return new Response('{}', { status: 500 });
		if (url.startsWith('/api/models?')) return json({ models: [...(local.state === 'ready' ? [{ id: 'omlx/local', litellm_model: 'omlx/local', name: 'Local', connection: 'omlx', status: 'ready' }] : []), { id: 'codex/vendor-default', litellm_model: 'codex/vendor-default', name: 'Vendor default', connection: 'codex', provider: 'codex', backend: 'api', status: 'ready', is_default: true, runs_on: [{ account_id: 'account-1', selected: true, status: 'ready' }] }] });
		if (url.startsWith('/api/corsia-agent')) return json({ target: { thread_id: 'corsia-thread' } });
		if (url === '/api/settings/network-servers') return json({ servers: [{ id: 'local', provider: 'omlx', status: 'ready' }] });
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
		// The row said what was downloaded is deleted, so its stop asks for that.
		expect(vi.mocked(fetch).mock.calls.findLast(([url]) => url === '/api/providers/local/cancel')?.[1]?.body).toBe('{"delete_files":true}');
		expect(row().textContent).not.toContain(STOP_FAILED);
		expect(row().textContent).not.toContain('Downloading');
	});
});

// The service reports a ready model with no download under way as `stopped`.
const LOCAL_READY = { state: 'ready', local_state: 'stopped' };
const CHECK_FAILED = 'CORSIA couldn’t check your model sources. Try again.';
const localSwitch = () => row().querySelector<HTMLButtonElement>('button[aria-label="Local model"]')!;
const start = () => Array.from(host.querySelectorAll('button')).find((candidate) => candidate.textContent?.trim() === 'Start using CORSIA')!;
const codex = () => host.querySelector('section[aria-label="Codex"]')?.textContent ?? '';
const checkAgain = async () => { window.dispatchEvent(new Event('focus')); await settle(); };

describe('SetupScreen after a failed check of the model sources', () => {
	it('keeps what it last read when nothing answers', async () => {
		unreachable = true;
		await checkAgain();
		expect(host.textContent).toContain(CHECK_FAILED);
		expect(codex()).toContain('Ready');
		expect(row().textContent).not.toContain('To turn it off, sign in to a subscription');
		expect(host.textContent).not.toContain('add a cloud model');
		expect(start().disabled).toBe(false);
		localSwitch().click(); await settle();
		expect(row().textContent).toContain('Stop downloading the local model?');

		unreachable = false;
		await checkAgain();
		expect(host.textContent).not.toContain(CHECK_FAILED);
		expect(codex()).toContain('Ready');
	});

	it('drops a model whose source now reads signed out, when only the models could not be read', async () => {
		modelsFail = true; codexState = 'needs_auth';
		await checkAgain();
		expect(host.textContent).toContain(CHECK_FAILED);
		expect(codex()).not.toContain('Ready');
		expect(row().textContent).toContain('To turn it off, sign in to a subscription');
		expect(start().disabled).toBe(true);
	});

	it('says turning the ready local model off failed when nothing answers', async () => {
		local = { ...local, ...LOCAL_READY };
		await checkAgain();
		expect(row().textContent).toContain('Ready');
		unreachable = true;
		localSwitch().click(); await settle();
		expect(row().querySelector('.detail.err')?.textContent).toContain('CORSIA couldn’t turn off the local model.');
		expect(row().textContent).toContain('Ready');
	});

	it('reads the local model as off once it is off, when only the models could not be read', async () => {
		local = { ...local, ...LOCAL_READY };
		await checkAgain();
		local = { ...local, state: 'needs_setup', local_state: 'stopped', reason_code: 'not_running' }; modelsFail = true;
		localSwitch().click(); await settle();
		expect(host.textContent).toContain(CHECK_FAILED);
		expect(row().textContent).not.toContain('Ready');
		expect(row().textContent).toContain('Local model · Off');
		expect(row().textContent).not.toContain('Download');
		expect(codex()).toContain('Ready');
	});

	it('reads the local model as off once it is off, when nothing answers after that', async () => {
		local = { ...local, ...LOCAL_READY };
		await checkAgain();
		const answer = vi.mocked(fetch).getMockImplementation()!;
		vi.mocked(fetch).mockImplementation(async (input, init) => {
			const response = await answer(input, init);
			if (init?.method === 'POST' && String(input).endsWith('/lifecycle/stop')) unreachable = true;
			return response;
		});
		localSwitch().click(); await settle();
		expect(unreachable).toBe(true);
		expect(host.textContent).toContain(CHECK_FAILED);
		expect(row().textContent).not.toContain('Ready');
		expect(row().textContent).toContain('Local model · Off');
		expect(row().textContent).not.toContain('Download');
		expect(codex()).toContain('Ready');
	});

	it('counts nothing as working when the first check fails', async () => {
		await unmount(component!); modelsFail = true;
		component = mount(SetupScreen, { target: host, props: { resume: true, onExistingAccount: vi.fn(), onAccountCreated: vi.fn(), onFinished: vi.fn() } });
		flushSync(); await settle();
		expect(host.textContent).toContain(CHECK_FAILED);
		expect(start().disabled).toBe(true);
	});
});
