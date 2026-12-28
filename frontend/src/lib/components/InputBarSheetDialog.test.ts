import { flushSync, mount, unmount } from 'svelte';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

vi.mock('$lib/ws', () => ({ on: () => () => {}, sendMessage: vi.fn(), stopTurn: vi.fn() }));
vi.mock('$lib/product_events', () => ({ emitProductEvent: vi.fn() }));

import InputBar from './InputBar.svelte';
import { token } from '$lib/stores/auth';
import { connectionState } from '$lib/stores/connection';
import { activeModelId, models } from '$lib/stores/models';
import { activeThreadId, threads } from '$lib/stores/threads';

// The Add model window opened from the model sheet, through the real composer, sheet and window.
const catalog = [{
	id: 'network/one', name: 'Model One', size: '', backend: 'network', speed: '', status: 'ready' as const,
	capabilities: { context_window_max: 262144, supports_vision: true, supports_tools: true, supports_reasoning: false, reasoning_config: null },
}];
const recommended = {
	name: 'Gemma 4 31B IT', repository: 'google/gemma-4-31b-it', download_size_bytes: 20e9, download_size_gb: 20, context_window: 262144,
	quantization_bits: 4, relative_speed: 0.85, smarts_level: 4, tokens_per_second: 24, resident_bytes: 22e9, disk: { state: 'ready' },
};
const localSource = {
	source: 'omlx', name: 'Local model', state: 'ready', eligible: true, corsia_omlx: true, corsia_omlx_online: true, settings_download: null,
};

let host: HTMLElement;
let component: ReturnType<typeof mount>;
let requests: string[];

const sheet = () => host.querySelector<HTMLElement>('.action-sheet');
const dialog = () => document.querySelector<HTMLElement>('.modal-layer [role="dialog"]');
const backdrop = () => document.querySelector<HTMLElement>('.modal-layer .bg')!;
const control = (name: string) => [...document.querySelectorAll<HTMLElement>('button')].find((button) => button.textContent?.trim().startsWith(name));

/** A press as a browser makes it, by mouse or finger: the button takes focus only when nothing cancels the press. */
function press(target: HTMLElement) {
	const sent = ['pointerdown', 'mousedown'].map((type) => target.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true })));
	if (sent.every(Boolean)) target.focus();
	target.click();
	flushSync();
}

beforeEach(async () => {
	token.set('synthetic');
	connectionState.set('connected');
	activeThreadId.set('top-thread');
	activeModelId.set('network/one');
	models.set(catalog);
	threads.set([]);
	requests = [];
	vi.stubGlobal('fetch', vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
		const path = String(url);
		if (init?.method && init.method !== 'GET') requests.push(`${init.method} ${path.split('?')[0]}`);
		const body = path.includes('/local/recommendations') ? { state: 'ready', memory_gb: 64, disk_free_gb: 200, recommended_repository: recommended.repository, models: [recommended] }
			: path.includes('/providers/sources') ? { sources: [localSource] }
				: { models: catalog, preview: null };
		return { ok: true, status: 200, json: async () => body };
	}));
	host = document.body.appendChild(document.createElement('div'));
	component = mount(InputBar, { target: host, props: { onSend: vi.fn() } });
	flushSync();
	press([...host.querySelectorAll<HTMLElement>('[data-sheet-trigger]')].find((chip) => chip.textContent?.includes('Model One'))!);
	await vi.waitFor(() => { flushSync(); expect(control('Add a local model')).toBeDefined(); });
	press(control('Add a local model')!);
	await vi.waitFor(() => { flushSync(); expect(control('Speed')).toBeDefined(); });
});

afterEach(async () => {
	await unmount(component);
	document.body.innerHTML = '';
	vi.unstubAllGlobals();
	token.set(null);
	connectionState.set('disconnected');
	activeThreadId.set(null);
	activeModelId.set(null);
	models.set([]);
	threads.set([]);
});

it('stays open when its controls are pressed, and they work', async () => {
	press(control('Speed')!);
	expect(dialog(), 'the window after a press on Speed').not.toBeNull();
	expect(control('Speed')!.getAttribute('aria-checked')).toBe('true');
	press(control('Download')!);
	await vi.waitFor(() => expect(requests).toEqual(['POST /api/providers/local/downloads']));
	expect(dialog(), 'the window after a press on Download').not.toBeNull();
	// A toast is drawn over the window, outside it.
	press(document.body.appendChild(document.createElement('button')));
	expect(dialog(), 'the window after a press on a toast').not.toBeNull();
	expect(sheet()).not.toBeNull();
});

it('closes alone on a press beside it, as with Escape, and the next press outside closes the sheet', async () => {
	press(backdrop());
	await vi.waitFor(() => { flushSync(); expect(dialog()).toBeNull(); });
	expect(sheet()).not.toBeNull();
	press(document.body);
	expect(sheet()).toBeNull();
});

it('leaves a press outside to the sheet while it is fading out', () => {
	press(backdrop());
	expect(dialog()?.inert, 'the window is still on the page and lets presses through').toBe(true);
	expect(sheet()).not.toBeNull();
	press(document.body);
	expect(sheet()).toBeNull();
});

it('keeps the keys from the sheet until it has faded out', () => {
	press(backdrop());
	(document.activeElement as HTMLElement | null)?.blur();
	for (const key of ['Tab', 'Escape']) {
		document.body.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true }));
		flushSync();
		expect(document.activeElement, `focus after ${key}`).toBe(document.body);
		expect(sheet(), `the sheet after ${key}`).not.toBeNull();
	}
});
