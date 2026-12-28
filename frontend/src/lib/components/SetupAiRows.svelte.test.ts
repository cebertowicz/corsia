import { flushSync, mount, tick, unmount } from 'svelte';
import { describe, expect, it, vi } from 'vitest';
import { setupLocalRow } from '$lib/setupProviderRows';
import SetupAiRows, { type AiRow } from './SetupAiRows.svelte';
import SetupAiRowsTestHost from './SetupAiRowsTestHost.test.svelte';

const action = { label: 'Sign in', run: () => undefined };

describe('setup row progress', () => {
	it('renders the refusal verbatim beside its recovery action and retries', async () => {
		const start = vi.fn();
		const detail = 'Not loaded: needs 12 GB, 8 GB free for a model now';
		const fix = 'CORSIA couldn’t load the model because there isn’t enough free memory. Close other apps, then press Retry.';
		const row = setupLocalRow({ source: { source: 'omlx', name: 'Local model', state: 'needs_setup', local_state: 'start_failed', setup_error_code: 'load_refused', fix, detail }, pick: null, eligible: true, downloading: false, ready: false, startError: '', start, stop: () => {}, check: () => {} });
		const host = document.createElement('div'); document.body.appendChild(host);
		const component = mount(SetupAiRows, { target: host, props: { rows: [row] } }); flushSync();
		expect(host.textContent).toContain(detail);
		expect(host.textContent).toContain(fix);
		host.querySelector<HTMLButtonElement>('button')?.click();
		expect(start).toHaveBeenCalledOnce();
		await unmount(component); host.remove();
	});
	it('renders no more than one spinner for each progress and action shape', async () => {
		const rows: AiRow[] = [
			{ key: 'empty', name: 'Empty', meta: '' },
			{ key: 'busy', name: 'Busy', meta: '', busy: true },
			{ key: 'action', name: 'Action', meta: '', action },
			{ key: 'install', name: 'Installing', meta: '', busy: true, spinning: true, action },
			{ key: 'checking', name: 'Checking', meta: '', busy: true, spinning: true },
			{ key: 'button', name: 'Button', meta: '', action: { ...action, loading: true } },
			{ key: 'both', name: 'Both', meta: '', busy: true, spinning: true, action: { ...action, loading: true } },
			{ key: 'ready', name: 'Ready', meta: '', pill: { state: 'success', label: 'Ready' } },
		];
		const host = document.createElement('div'); document.body.appendChild(host);
		const component = mount(SetupAiRows, { target: host, props: { rows } }); flushSync();
		expect([...host.querySelectorAll('section')].map((row) => row.querySelectorAll('.spinner').length)).toEqual([0, 1, 0, 1, 1, 1, 1, 0]);
		expect(host.querySelector<HTMLButtonElement>('section[aria-label="Both"] button')?.disabled).toBe(true);
		await unmount(component); host.remove();
	});
});

describe('setup row after a press', () => {
	const failed: AiRow = { key: 'omlx', name: 'Local model', meta: 'Downloading 42%', detail: 'It failed.', error: true, metaIsStatus: true, reference: '7K3M9Q', toggle: { on: true, run: () => undefined } };
	const row = (host: HTMLElement) => host.querySelector('section[aria-label="Local model"]')!;
	const button = (host: HTMLElement, label: string) => [...host.querySelectorAll('button')].find((candidate) => candidate.textContent?.trim() === label)!;
	async function open(rows: AiRow[]) {
		const host = document.createElement('div'); document.body.appendChild(host);
		const component = mount(SetupAiRowsTestHost, { target: host, props: { initial: rows } }); flushSync();
		return { host, show: (next: AiRow[]) => { component.show(next); flushSync(); }, close: async () => { await unmount(component); host.remove(); } };
	}

	it('announces an error and leaves an ordinary detail quiet', async () => {
		const { host, show, close } = await open([{ ...failed, error: false }]);
		expect(host.querySelector('[role="alert"]')).toBeNull();
		show([failed]);
		expect(host.querySelector('[role="alert"]')?.textContent).toBe('It failed.');
		await close();
	});

	it('announces the whole failure where the line under the name carries it', async () => {
		const { host, show, close } = await open([{ key: 'codex', name: 'Codex', meta: 'Waiting for your sign-in…', busy: true }]);
		const alerts = () => [...host.querySelectorAll('[role="alert"]')].map((alert) => alert.textContent);
		const quiet = host.querySelector('.row-meta');
		expect(alerts()).toEqual([]);
		show([{ key: 'codex', name: 'Codex', meta: 'Sign-in didn’t finish.', error: true, action }]);
		expect(alerts()).toEqual(['Sign-in didn’t finish.']);
		// A new element, not a role added to the line that was there.
		expect(host.querySelector('[role="alert"]')).not.toBe(quiet);
		show([{ key: 'omlx', name: 'Local model', meta: 'Close other apps, then press Retry.', detail: 'Not loaded: needs 12 GB', error: true }]);
		expect(alerts()).toEqual(['Close other apps, then press Retry.', 'Not loaded: needs 12 GB']);
		await close();
	});

	it('keeps a running download out of the announcement of a stop that failed', async () => {
		const local = (percent: number) => setupLocalRow({ source: { source: 'omlx', name: 'Local model', state: 'needs_setup', local_state: 'downloading', download_percent: percent }, pick: null, eligible: true, downloading: true, ready: false, startError: '', cloudReady: true, stopFailed: {}, start: () => {}, stop: () => {}, check: () => {} });
		const { host, show, close } = await open([local(42)]);
		const alerts = () => [...host.querySelectorAll('[role="alert"]')].map((alert) => alert.textContent);
		const heard = alerts();
		expect(heard).toEqual([expect.stringMatching(/^Couldn’t cancel/)]);
		show([local(43)]);
		expect(host.textContent).toContain('Downloading 43%');
		expect(alerts()).toEqual(heard);
		await close();
	});

	it('moves focus to the switch when the pressed button goes away', async () => {
		const asking: AiRow = { ...failed, error: false, reference: undefined, detail: 'Stop?', confirm: [{ label: 'Stop download', run: () => show([{ ...failed, detail: undefined, reference: undefined, error: false }]) }] };
		const { host, show, close } = await open([asking]);
		button(host, 'Stop download').focus(); button(host, 'Stop download').click(); flushSync();
		expect(document.activeElement).toBe(row(host).querySelector('button[aria-label="Local model"]'));
		await close();
	});

	it('moves focus to the control that replaces a focused switch, and leaves focus elsewhere alone', async () => {
		const { host, show, close } = await open([failed]);
		row(host).querySelector<HTMLButtonElement>('button[aria-label="Local model"]')!.focus();
		show([{ key: 'omlx', name: 'Local model', meta: '', action: { label: 'Download', run: () => undefined } }]);
		expect(document.activeElement).toBe(button(host, 'Download'));
		(document.activeElement as HTMLElement).blur();
		show([failed]);
		expect(document.activeElement).toBe(document.body);
		await close();
	});

	it('says when the report could not be saved, again on each press, until it is saved or the failure changes', async () => {
		let answer = 'CORSIA couldn’t save the report. Try again.';
		const reported: AiRow = { ...failed, more: [{ label: 'Save a report', run: async () => answer }] };
		const { host, show, close } = await open([reported]);
		const press = async () => { button(host, 'Save a report').click(); await tick(); await tick(); flushSync(); };
		const alerts = () => [...host.querySelectorAll('[role="alert"]')].map((item) => item.textContent);
		await press();
		expect(alerts()).toEqual(['It failed.', answer]);
		// The same words again are a new alert, which is what makes a screen reader say them again.
		const first = [...host.querySelectorAll('[role="alert"]')].at(-1);
		await press();
		expect(alerts()).toEqual(['It failed.', answer]);
		expect([...host.querySelectorAll('[role="alert"]')].at(-1)).not.toBe(first);
		show([{ ...reported, reference: 'AAAAAA' }]);
		expect(alerts()).toEqual(['It failed.']);
		show([reported]); answer = '';
		await press();
		expect(alerts()).toEqual(['It failed.']);
		await close();
	});
});
