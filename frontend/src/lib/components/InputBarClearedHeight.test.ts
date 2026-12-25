import { flushSync, mount, unmount } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('$lib/ws', () => ({ sendMessage: vi.fn(() => 'input-1'), stopTurn: vi.fn(), on: vi.fn(() => () => {}) }));
vi.mock('$lib/product_events', () => ({ emitProductEvent: vi.fn() }));

import InputBar from './InputBar.svelte';
import { composerThreadDrafts } from './composerDrafts';
import { token } from '$lib/stores/auth';
import { connectionState } from '$lib/stores/connection';
import { activeModelId, models } from '$lib/stores/models';
import { activeThreadId, threads } from '$lib/stores/threads';

/**
 * A box that grows and empties inside one frame reports no size change to an observer that already watches it, so nothing
 * else takes back the room kept for it under the last message (#1973).
 */
let host: HTMLElement;
let component: Record<string, any>;
let queuedRow = 0;

/** Reports like a browser: once per layout, only what changed since its own last report. */
class LayoutObserver {
	static live = new Set<LayoutObserver>();
	seen = new Map<HTMLElement, number>();
	constructor(readonly report: ResizeObserverCallback) { LayoutObserver.live.add(this); }
	observe(el: HTMLElement) { this.seen.set(el, 0); }
	unobserve(el: HTMLElement) { this.seen.delete(el); }
	disconnect() { this.seen.clear(); }
	layout() {
		const changed = [...this.seen].filter(([el, height]) => el.offsetHeight !== height).map(([el]) => el);
		for (const el of changed) this.seen.set(el, el.offsetHeight);
		if (changed.length) this.report(changed.map((target) => ({ target }) as unknown as ResizeObserverEntry), this as unknown as ResizeObserver);
	}
}
const layout = () => { for (const observer of [...LayoutObserver.live]) observer.layout(); };
/** Every pending promise and state change, with no layout in between. */
const settle = async () => { await new Promise((done) => setTimeout(done, 0)); flushSync(); };

beforeEach(async () => {
	queuedRow = 0;
	LayoutObserver.live.clear();
	vi.stubGlobal('ResizeObserver', LayoutObserver);
	composerThreadDrafts.clear();
	token.set('token');
	connectionState.set('connected');
	activeModelId.set('network/model');
	models.set([{ id: 'network/model', name: 'Network Model', size: '', backend: 'network', speed: '', status: 'ready' }]);
	threads.set([]);
	activeThreadId.set('thread-1');
	vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ preview: null }) })));
	host = document.createElement('div');
	document.body.appendChild(host);
	component = mount(InputBar, { target: host, props: { onSend: vi.fn() } });
	flushSync();
	const box = host.querySelector<HTMLElement>('.input-floater')!;
	const field = host.querySelector<HTMLElement>('[contenteditable]')!;
	Object.defineProperty(box, 'offsetHeight', { configurable: true, get: () => (field.textContent ? 186 : 64) + queuedRow });
	await settle();
	layout();
	await component.setText('a long message');
	expect(reserved()).toBe('186px');
});

afterEach(() => {
	unmount(component);
	host.remove();
	vi.unstubAllGlobals();
	composerThreadDrafts.clear();
	token.set(null);
	connectionState.set('disconnected');
	activeThreadId.set(null);
	activeModelId.set(null);
	models.set([]);
});

const reserved = () => host.style.getPropertyValue('--input-bar-height');

const send = async () => {
	flushSync();
	host.querySelector('[contenteditable]')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', metaKey: true, bubbles: true, cancelable: true }));
	await vi.waitFor(() => expect(host.querySelector('[contenteditable]')!.textContent).toBe(''));
};

describe('the room kept for the message box after it empties', () => {
	it('closes when the message is sent', async () => {
		await send();
		await settle();
		layout();

		expect(reserved()).toBe('64px');
	});

	it('closes when a queued row shows as the message goes and leaves before the frame is drawn', async () => {
		queuedRow = 60;
		await send();
		await settle();
		queuedRow = 0;
		layout();

		expect(reserved()).toBe('64px');
	});

	it('closes when a chat with no draft opens', async () => {
		activeThreadId.set('thread-2');
		await settle();
		await settle();
		layout();

		expect(host.querySelector('[contenteditable]')!.textContent).toBe('');
		expect(reserved()).toBe('64px');
	});
});
