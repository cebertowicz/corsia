import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { activeThreadId, messages } from '$lib/stores/threads';
import { createPager } from '$lib/messagePager';
import { createChatReplyJumper } from './chatReplyJump';
import type { RunLoad, RunStub } from '$lib/focusRuns';

const destination = (id: string) => ({ pane: 'chat-replies', id, seq: 5, cid: 'c1' });
const row = (id: string, thread = 't1') => ({ id, thread_id: thread, seq: 5, chat_comments: [{ id: `comment-${id}`, cid: 'c1' }] } as never);
let element: HTMLElement;

beforeEach(() => {
	activeThreadId.set('t1');
	messages.set([]);
	element = document.createElement('div');
	element.innerHTML = '<div data-message-id="a"><span role="button" data-comment-ids="comment-a"></span></div><div data-message-id="b"><span role="button" data-comment-ids="comment-b"></span></div>';
	document.body.append(element);
	vi.stubGlobal('requestAnimationFrame', (fn: FrameRequestCallback) => { queueMicrotask(() => fn(0)); return 1; });
	vi.stubGlobal('matchMedia', () => ({ matches: false }));
	vi.stubGlobal('CSS', { escape: (value: string) => value });
	HTMLElement.prototype.scrollIntoView = vi.fn();
});
afterEach(() => { element.remove(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

function setup(overrides: { runs?: RunStub[]; loads?: () => Record<string, RunLoad>; loadRun?: (run: RunStub) => Promise<void> } = {}) {
	const pager = createPager({ hasMore: true, oldestId: 'old' });
	const loadOlder = vi.fn(async () => { messages.set([row('a')]); pager.oldestId = 'a'; });
	const loadRun = vi.fn(overrides.loadRun ?? (async () => {}));
	let generation = 1;
	const missed = vi.fn();
	const holdLandings = vi.fn();
	const jumper = createChatReplyJumper({
		pager: () => pager, runs: () => overrides.runs ?? [], loads: overrides.loads ?? (() => ({})),
		loadOlder, loadRun, element: () => element, generation: () => generation, missed, holdLandings,
	});
	return { pager, jumper, loadOlder, loadRun, missed, holdLandings, invalidate: () => { generation++; } };
}

describe('reply navigation while the pager settles', () => {
	it('waits for an in-flight page, then continues the existing page walk', async () => {
		const { pager, jumper, loadOlder } = setup();
		pager.loading = true;
		jumper.jump(destination('a'));
		expect(loadOlder).not.toHaveBeenCalled();
		pager.loading = false;
		jumper.resume();
		await vi.waitFor(() => expect(element.querySelector('[data-comment-ids]')?.classList.contains('chat-reply-mark-landed')).toBe(true));
		expect(loadOlder).toHaveBeenCalledTimes(1);
	});

	it('keeps the most recent click through an error until the existing retry succeeds', async () => {
		const { pager, jumper, loadOlder } = setup();
		pager.error = true;
		jumper.jump(destination('a'));
		jumper.jump(destination('b'));
		pager.loading = true;
		pager.error = false;
		jumper.resume();
		expect(loadOlder).not.toHaveBeenCalled();
		messages.set([row('b')]);
		pager.loading = false;
		jumper.resume();
		await vi.waitFor(() => expect(element.querySelector('[data-message-id="b"] [data-comment-ids]')?.classList.contains('chat-reply-mark-landed')).toBe(true));
		expect(element.querySelector('[data-message-id="a"] [data-comment-ids]')?.classList.contains('chat-reply-mark-landed')).toBe(false);
	});

	it('discards a queued click when the thread generation changes', async () => {
		const { pager, jumper, loadOlder, invalidate } = setup();
		pager.loading = true;
		jumper.jump(destination('a'));
		activeThreadId.set('t2');
		invalidate();
		activeThreadId.set('t1');
		pager.loading = false;
		jumper.resume();
		await Promise.resolve();
		expect(loadOlder).not.toHaveBeenCalled();
	});

	it('retains a click when its own page read fails, and resumes after retry', async () => {
		const { pager, jumper, loadOlder } = setup();
		loadOlder.mockImplementationOnce(async () => { pager.error = true; });
		jumper.jump(destination('a'));
		await vi.waitFor(() => expect(pager.error).toBe(true));
		pager.error = false;
		messages.set([row('a')]);
		jumper.resume();
		await vi.waitFor(() => expect(element.querySelector('[data-comment-ids]')?.classList.contains('chat-reply-mark-landed')).toBe(true));
		expect(loadOlder).toHaveBeenCalledTimes(1);
	});

	it('continues through the Focus run loader after pager recovery', async () => {
		const stub = { firstSeq: 1, lastSeq: 9, firstId: 'first', lastId: 'last' } as RunStub;
		const { pager, jumper, loadRun, loadOlder } = setup({ runs: [stub], loadRun: async () => { messages.set([row('a')]); } });
		pager.loading = true;
		jumper.jump(destination('a'));
		pager.loading = false;
		jumper.resume();
		await vi.waitFor(() => expect(loadRun).toHaveBeenCalledTimes(1));
		await vi.waitFor(() => expect(element.querySelector('[data-comment-ids]')?.classList.contains('chat-reply-mark-landed')).toBe(true));
		expect(loadOlder).not.toHaveBeenCalled();
	});

	const stub = { firstSeq: 1, lastSeq: 9, firstId: 'first', lastId: 'last' } as RunStub;
	const load = (state: Partial<RunLoad>): RunLoad => ({ oldestId: null, hasMore: true, loading: false, error: false, coveredFirstId: 'first', ...state });

	it('waits for a Focus run read already in flight, then lands', async () => {
		let loads: Record<string, RunLoad> = { last: load({ loading: true }) };
		const { jumper, loadRun } = setup({ runs: [stub], loads: () => loads });
		jumper.jump(destination('a'));
		await Promise.resolve();
		expect(loadRun).not.toHaveBeenCalled();
		messages.set([row('a')]);
		loads = { last: load({ loading: false }) };
		jumper.resume();
		await vi.waitFor(() => expect(element.querySelector('[data-comment-ids]')?.classList.contains('chat-reply-mark-landed')).toBe(true));
		expect(loadRun).not.toHaveBeenCalled();
	});

	it('keeps the click through a failed Focus run read until its retry succeeds', async () => {
		let loads: Record<string, RunLoad> = {};
		const { jumper, loadRun } = setup({ runs: [stub], loads: () => loads, loadRun: async () => { loads = { last: load({ error: true }) }; } });
		jumper.jump(destination('a'));
		await vi.waitFor(() => expect(loadRun).toHaveBeenCalledTimes(1));
		jumper.resume();
		await Promise.resolve();
		expect(loadRun).toHaveBeenCalledTimes(1);
		messages.set([row('a')]);
		loads = { last: load({ error: false }) };
		jumper.resume();
		await vi.waitFor(() => expect(element.querySelector('[data-comment-ids]')?.classList.contains('chat-reply-mark-landed')).toBe(true));
	});
});

describe('a message another screen asked for', () => {
	const asked = { threadId: 't1', messageId: 'a', seq: 5 };
	const rowOf = (id: string) => element.querySelector<HTMLElement>(`[data-message-id="${id}"]`)!;

	it('loads older pages until it has the message, then focuses and marks the whole message until the next press', async () => {
		const { jumper, loadOlder } = setup();
		jumper.jumpToMessage(asked);
		await vi.waitFor(() => expect(rowOf('a').classList.contains('chat-message-landed')).toBe(true));
		expect(loadOlder).toHaveBeenCalledTimes(1);
		expect(document.activeElement).toBe(rowOf('a'));
		window.dispatchEvent(new Event('pointerdown'));
		expect(rowOf('a').classList.contains('chat-message-landed')).toBe(false);
	});

	it('holds the chat there once landed, before the browser has reported the scroll', async () => {
		messages.set([row('a')]);
		const { jumper, holdLandings } = setup();
		const landedWhenHeld: boolean[] = [];
		holdLandings.mockImplementation(() => { landedWhenHeld.push(rowOf('a').classList.contains('chat-message-landed')); });
		jumper.jumpToMessage(asked);
		await vi.waitFor(() => expect(landedWhenHeld).toEqual([false, true]));
	});

	it('still lands when the chat it opened reads its first page again', async () => {
		const { pager, jumper, invalidate } = setup();
		pager.loading = true;
		jumper.jumpToMessage(asked);
		invalidate();
		pager.loading = false;
		jumper.resume();
		await vi.waitFor(() => expect(rowOf('a').classList.contains('chat-message-landed')).toBe(true));
	});

	it('says so when the whole chat has been read and the message is not in it', async () => {
		const { pager, jumper, loadOlder, missed } = setup();
		loadOlder.mockImplementation(async () => { messages.set([row('b')]); pager.oldestId = 'b'; pager.hasMore = false; });
		jumper.jumpToMessage(asked);
		await vi.waitFor(() => expect(missed).toHaveBeenCalledTimes(1));
		expect(element.querySelector('.chat-message-landed')).toBeNull();
	});

	it('marks nothing once the person is in another chat', async () => {
		const { pager, jumper, loadOlder } = setup();
		pager.loading = true;
		jumper.jumpToMessage(asked);
		activeThreadId.set('t2');
		pager.loading = false;
		jumper.resume();
		await Promise.resolve();
		expect(loadOlder).not.toHaveBeenCalled();
		expect(element.querySelector('.chat-message-landed')).toBeNull();
	});
});
