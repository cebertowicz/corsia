import { flushSync, mount, unmount } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import ChatPanel from './ChatPanel.svelte';
import { withEmptyAttentionQueue } from '../__tests__/fixtures/attentionQueue';
import { withOpenTime } from '../__tests__/fixtures/openTimeServer';
import { token } from '$lib/stores/auth';
import { activeThreadId, messages, threads } from '$lib/stores/threads';
import { _resetSubagentHydrationForTests, subagentMeta } from '$lib/stores/subagents';
import { _cancelPendingMessageCardRefreshForTests } from '$lib/stores/messageCardRefresh';
import { afterFirstPage } from '$lib/chatFirstPage';

/** Opening a chat records its first-page read, which the file list beside it waits for. */

const originalFetch = globalThis.fetch;
let host: HTMLElement;
let component: Record<string, any> | null = null;

beforeEach(() => {
	vi.spyOn(console, 'error').mockImplementation(() => {});
	token.set('tok');
	threads.set([{ id: 'thread-b', title: 'Thread B' } as never]);
	activeThreadId.set(null);
	messages.set([]);
	subagentMeta.set(new Map());
	_resetSubagentHydrationForTests();
	host = document.createElement('div');
	document.body.appendChild(host);
});

afterEach(() => {
	if (component) unmount(component);
	component = null;
	_cancelPendingMessageCardRefreshForTests();
	host.remove();
	vi.restoreAllMocks();
	messages.set([]);
	globalThis.fetch = originalFetch;
	activeThreadId.set(null);
});

const settled = async (p: Promise<void>) => {
	let done = false;
	void p.then(() => (done = true));
	for (let i = 0; i < 5; i++) await Promise.resolve();
	return done;
};

describe('ChatPanel first page goes before the file list', () => {
	it('holds the file list for this chat until its first page is shown', async () => {
		let answer!: () => void;
		const page = new Promise<void>((r) => (answer = r));
		const base = vi.fn(async (input: RequestInfo | URL) => {
			if (String(input).includes('/messages?')) {
				await page;
				return { ok: true, status: 200, json: async () => ({ messages: [], has_more: false, oldest_id: null }) };
			}
			return { ok: true, status: 200, json: async () => ({ thread_kind: 'chat' }) };
		}) as unknown as typeof fetch;
		globalThis.fetch = withOpenTime(withEmptyAttentionQueue(base), () => ({}));
		component = mount(ChatPanel, { target: host, props: { onOpenLightbox: () => {} } });
		flushSync();

		const opening = component.selectThread('thread-b');
		await vi.waitFor(() => expect(base).toHaveBeenCalledWith(expect.stringContaining('/messages?'), expect.anything()));
		expect(await settled(afterFirstPage('thread-b'))).toBe(false);

		answer();
		await opening;
		expect(await settled(afterFirstPage('thread-b'))).toBe(true);
	});
});
