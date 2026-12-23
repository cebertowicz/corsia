import { flushSync, mount, tick, unmount } from 'svelte';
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
 * A box that grows and empties inside one frame reports no size change, so nothing else
 * takes back the room kept for it under the last message (#1973). No observer fires here.
 */
let host: HTMLElement;
let component: Record<string, any>;

beforeEach(async () => {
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
	Object.defineProperty(box, 'offsetHeight', { configurable: true, get: () => (field.textContent ? 186 : 64) });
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

describe('the room kept for the message box after it empties', () => {
	it('closes when the message is sent', async () => {
		flushSync();
		host.querySelector('[contenteditable]')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', metaKey: true, bubbles: true, cancelable: true }));
		await vi.waitFor(() => expect(host.querySelector('[contenteditable]')!.textContent).toBe(''));
		await tick();

		expect(reserved()).toBe('64px');
	});

	it('closes when a chat with no draft opens', async () => {
		activeThreadId.set('thread-2');
		flushSync();
		await tick();
		await tick();

		expect(host.querySelector('[contenteditable]')!.textContent).toBe('');
		expect(reserved()).toBe('64px');
	});
});
