import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { get } from 'svelte/store';
import { registerHomeLifecycle } from '$lib/homeLifecycle';
import { coreSettings, loadSettings, settingsLoadError, settingsLoading, updateSettings } from './settings';

/** Answers each settings read `delay` ms after it was asked. */
function slowServer(delay: number, answer: () => { ok: boolean; status: number; json: () => Promise<unknown> }) {
	const fetchMock = vi.fn(() => new Promise((resolve) => { setTimeout(() => resolve(answer()), delay); }));
	vi.stubGlobal('fetch', fetchMock);
	return fetchMock;
}

function connectHome(): () => void {
	const listeners = new Map<string, (data: unknown) => void>();
	const teardown = registerHomeLifecycle({
		token: () => null, activeThreadId: () => null, activeView: () => 'activity', threads: () => [],
		loadThreads: vi.fn(), loadModels: vi.fn(), loadSettings, loadUpdateStatus: vi.fn(),
		pollSystem: vi.fn(), checkSecurityAlert: vi.fn(), selectThread: vi.fn(async () => {}), setActiveView: vi.fn(),
		chatPanel: () => undefined, connect: vi.fn(),
		on: (event, callback) => {
			listeners.set(event, callback);
			return () => listeners.delete(event);
		},
	});
	listeners.get('connected')?.(undefined);
	return teardown;
}

describe('A settings read slower than the 30-second refresh', () => {
	let teardown: () => void = () => {};

	beforeEach(() => {
		vi.useFakeTimers();
		vi.spyOn(console, 'error').mockImplementation(() => {});
		coreSettings.set(null);
	});

	afterEach(() => {
		teardown();
		vi.clearAllTimers();
		vi.useRealTimers();
		vi.unstubAllGlobals();
		vi.restoreAllMocks();
		coreSettings.set(null);
		settingsLoading.set(false);
		settingsLoadError.set(false);
	});

	it('shows its failure when it fails', async () => {
		slowServer(35_000, () => ({ ok: false, status: 503, json: async () => ({}) }));
		teardown = connectHome();

		await vi.advanceTimersByTimeAsync(36_000);

		expect(get(settingsLoadError)).toBe(true);
		expect(get(settingsLoading)).toBe(false);
	});

	it('keeps showing its failure when the next refresh starts', async () => {
		slowServer(59_000, () => ({ ok: false, status: 503, json: async () => ({}) }));
		teardown = connectHome();

		await vi.advanceTimersByTimeAsync(59_500);
		expect(get(settingsLoadError)).toBe(true);
		await vi.advanceTimersByTimeAsync(1_500);

		expect(get(settingsLoading)).toBe(true);
		expect(get(settingsLoadError)).toBe(true);
	});

	it('shows the settings when it answers', async () => {
		slowServer(35_000, () => ({ ok: true, status: 200, json: async () => ({ usage_sharing: true }) }));
		teardown = connectHome();

		await vi.advanceTimersByTimeAsync(36_000);

		expect(get(coreSettings)?.usage_sharing).toBe(true);
		expect(get(settingsLoading)).toBe(false);
	});
});

describe('Settings reads that overlap', () => {
	type Answer = { ok: boolean; status?: number; json: () => Promise<unknown> };
	let reads: ((answer: Answer) => void)[] = [];
	const good = (usage_sharing: boolean): Answer => ({ ok: true, json: async () => ({ usage_sharing }) });
	const bad: Answer = { ok: false, status: 503, json: async () => ({}) };

	beforeEach(() => {
		reads = [];
		vi.spyOn(console, 'error').mockImplementation(() => {});
		vi.stubGlobal('fetch', vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
			if (init?.method === 'PATCH') return Promise.resolve(good(false));
			return new Promise<Answer>((resolve) => { reads.push(resolve); });
		}));
		coreSettings.set(null);
	});

	afterEach(() => {
		vi.unstubAllGlobals();
		vi.restoreAllMocks();
		coreSettings.set(null);
		settingsLoading.set(false);
		settingsLoadError.set(false);
	});

	it('clears an earlier failure when the later read answers', async () => {
		const [first, second] = [loadSettings(), loadSettings()];
		reads[0](bad);
		await first;
		expect(get(settingsLoadError)).toBe(true);

		reads[1](good(true));
		await second;

		expect(get(coreSettings)?.usage_sharing).toBe(true);
		expect(get(settingsLoadError)).toBe(false);
		expect(get(settingsLoading)).toBe(false);
	});

	it.each([['answers', good(false)], ['fails', bad]])('keeps the later answer when the earlier read %s after it', async (_how, late) => {
		const [first, second] = [loadSettings(), loadSettings()];
		reads[1](good(true));
		await second;
		reads[0](late);
		await first;

		expect(get(coreSettings)?.usage_sharing).toBe(true);
		expect(get(settingsLoadError)).toBe(false);
		expect(get(settingsLoading)).toBe(false);
	});

	it('does not show a read from before a save while the save is being read back', async () => {
		const before = loadSettings();
		const save = updateSettings({ usage_sharing: false });
		await vi.waitFor(() => expect(reads).toHaveLength(2));
		reads[0](good(true));
		await before;
		expect(get(coreSettings)?.usage_sharing).toBeUndefined();

		reads[1](good(false));
		await save;
		expect(get(coreSettings)?.usage_sharing).toBe(false);
	});
});
