import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { activeThreadId, messages } from '$lib/stores/threads';
import { createPager, refreshPager } from '$lib/messagePager';
import { createChatReplyJumper } from './chatReplyJump';
import type { RunLoad, RunStub } from '$lib/focusRuns';
import { MessageListScrollControl, onReaderPlaced } from './messageListScrollControl';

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
	const firstPage = { missing: false };
	const missed = vi.fn();
	const holdLandings = vi.fn();
	const jumper = createChatReplyJumper({
		pager: () => pager, firstPageMissing: () => firstPage.missing, runs: () => overrides.runs ?? [], loads: overrides.loads ?? (() => ({})),
		loadOlder, loadRun, element: () => element, generation: () => generation, missed, holdLandings,
	});
	return { pager, firstPage, jumper, loadOlder, loadRun, missed, holdLandings, invalidate: () => { generation++; } };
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

	it('keeps loading older pages when a re-read of the newest page cuts one off', async () => {
		// A re-read swaps in a fresh pager and drops the older page in flight, so that read ends without moving the cursor.
		let pager = createPager({ hasMore: true, oldestId: 'old' });
		const loadOlder = vi.fn(async () => {
			if (loadOlder.mock.calls.length === 1) { pager = refreshPager(pager); return; }
			messages.set([row('a')]); pager.oldestId = 'a';
		});
		const jumper = createChatReplyJumper({
			pager: () => pager, firstPageMissing: () => false, runs: () => [], loads: () => ({}), loadOlder, loadRun: async () => {}, element: () => element, generation: () => 1,
		});
		jumper.jump(destination('a'));
		await vi.waitFor(() => expect(element.querySelector('[data-comment-ids]')?.classList.contains('chat-reply-mark-landed')).toBe(true));
		expect(loadOlder).toHaveBeenCalledTimes(2);
	});

	it('stops when an older page brings nothing further back', async () => {
		const { jumper, loadOlder } = setup();
		loadOlder.mockImplementation(async () => {});
		jumper.jump(destination('a'));
		await new Promise(resolve => setTimeout(resolve, 20));
		expect(loadOlder).toHaveBeenCalledTimes(1);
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

	const settled = () => new Promise(resolve => setTimeout(resolve, 20));
	const landedOn = (id: string) => element.querySelector(`[data-message-id="${id}"] [data-comment-ids]`)?.classList.contains('chat-reply-mark-landed');

	it('ends a jump whose older page failed once a re-read of the newest page replaces the pager', async () => {
		// The re-read clears the failure and its Retry with no word from the person, who may have gone back to reading.
		let pager = createPager({ hasMore: true, oldestId: 'old' });
		const loadOlder = vi.fn(async () => { pager.error = true; });
		const jumper = createChatReplyJumper({
			pager: () => pager, firstPageMissing: () => false, runs: () => [], loads: () => ({}), loadOlder, loadRun: async () => {}, element: () => element, generation: () => 1,
		});
		jumper.jump(destination('a'));
		await settled();
		pager = refreshPager(pager);
		messages.set([row('a')]);
		jumper.resume();
		await settled();
		expect(landedOn('a')).toBe(false);
		expect(loadOlder).toHaveBeenCalledTimes(1);
	});

	it('still lands when the person retried and a re-read replaces the pager during that read', async () => {
		let pager = createPager({ hasMore: true, oldestId: 'old' });
		const loadOlder = vi.fn(async () => { pager.error = true; });
		const jumper = createChatReplyJumper({
			pager: () => pager, firstPageMissing: () => false, runs: () => [], loads: () => ({}), loadOlder, loadRun: async () => {}, element: () => element, generation: () => 1,
		});
		jumper.jump(destination('a'));
		await settled();
		pager.error = false;
		pager.loading = true; // the person's Retry
		jumper.resume();
		pager = refreshPager(pager);
		messages.set([row('a')]);
		jumper.resume();
		await vi.waitFor(() => expect(landedOn('a')).toBe(true));
	});

	it('asks once more, not without end, when a re-read moves a Focus run\'s newest end and its reads fail', async () => {
		let runs = [stub];
		let loads: Record<string, RunLoad> = {};
		const loadRun = vi.fn(async (run: RunStub) => {
			if (loadRun.mock.calls.length > 20) throw new Error('unbounded');
			runs = [{ ...stub, lastSeq: 12, lastId: 'newer' }];
			loads = { ...loads, [run.lastId]: load({ error: true }) };
		});
		const pager = createPager({ hasMore: true, oldestId: 'old' });
		const jumper = createChatReplyJumper({
			pager: () => pager, firstPageMissing: () => false, runs: () => runs, loads: () => loads, loadOlder: async () => {}, loadRun, element: () => element, generation: () => 1,
		});
		jumper.jump(destination('a'));
		await settled();
		expect(loadRun.mock.calls.map(([run]) => run.lastId)).toEqual(['last', 'newer']);
	});

	it('ends a jump whose Focus run read failed once a re-read moves that run\'s newest end', async () => {
		let runs = [stub];
		let loads: Record<string, RunLoad> = {};
		const loadRun = vi.fn(async (run: RunStub) => { loads = { ...loads, [run.lastId]: load({ error: true }) }; });
		let pager = createPager({ hasMore: true, oldestId: 'old' });
		const jumper = createChatReplyJumper({
			pager: () => pager, firstPageMissing: () => false, runs: () => runs, loads: () => loads, loadOlder: async () => {}, loadRun, element: () => element, generation: () => 1,
		});
		jumper.jump(destination('a'));
		await settled();
		pager = refreshPager(pager);
		runs = [{ ...stub, lastSeq: 12, lastId: 'newer' }];
		jumper.resume();
		await settled();
		expect(loadRun).toHaveBeenCalledTimes(1);
	});

	it.each(['run first', 'page first'])('lands after both a Focus run read and an older page failed and the person retried each, %s', async (order) => {
		let loads: Record<string, RunLoad> = {};
		const { pager, jumper, loadRun } = setup({ runs: [stub], loads: () => loads, loadRun: async () => { loads = { last: load({ error: true }) }; } });
		const retryRun = () => { loads = { last: load({ error: false }) }; jumper.resume(); };
		const retryPage = () => { pager.error = false; jumper.resume(); };
		jumper.jump(destination('a'));
		await settled();
		pager.error = true; // the person scrolled to the top and that page failed too
		jumper.resume();
		const [first, second] = order === 'run first' ? [retryRun, retryPage] : [retryPage, retryRun];
		first();
		await settled();
		expect(landedOn('a')).toBe(false);
		expect(loadRun).toHaveBeenCalledTimes(1);
		messages.set([row('a')]);
		second();
		await vi.waitFor(() => expect(landedOn('a')).toBe(true));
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

	it('still lands when opening the chat replaces the last one’s transcript', async () => {
		const { pager, jumper, invalidate } = setup();
		pager.loading = true;
		jumper.jumpToMessage(asked);
		invalidate();
		pager.loading = false;
		jumper.resume();
		await vi.waitFor(() => expect(rowOf('a').classList.contains('chat-message-landed')).toBe(true));
	});

	it('still lands when the last chat had a failed read', async () => {
		let pager = createPager({ hasMore: true, oldestId: 'old' });
		pager.error = true;
		let generation = 1;
		const jumper = createChatReplyJumper({
			pager: () => pager, firstPageMissing: () => false, runs: () => [], loads: () => ({}), loadOlder: async () => {}, loadRun: async () => {},
			element: () => element, generation: () => generation,
		});
		jumper.jumpToMessage(asked);
		pager = createPager(); generation++;
		messages.set([row('a')]);
		jumper.resume();
		await vi.waitFor(() => expect(rowOf('a').classList.contains('chat-message-landed')).toBe(true));
	});

	it('waits for a first page that could not be read, says nothing is missing, and lands once it is read again', async () => {
		const { pager, firstPage, jumper, loadOlder, missed } = setup();
		Object.assign(pager, { hasMore: false, oldestId: null });
		firstPage.missing = true;
		jumper.jumpToMessage(asked);
		jumper.resume();
		await new Promise((done) => setTimeout(done, 5));
		expect(missed).not.toHaveBeenCalled();
		expect(loadOlder).not.toHaveBeenCalled();
		messages.set([row('a')]);
		firstPage.missing = false;
		jumper.resume();
		await vi.waitFor(() => expect(rowOf('a').classList.contains('chat-message-landed')).toBe(true));
		expect(missed).not.toHaveBeenCalled();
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

describe('a reply jump while the newest message is still growing', () => {
	const VIEWPORT = 500;
	const REPLY_AT = 300;

	it('leaves the reader at the reply when a line lands in the same frame', async () => {
		let content = 5000;
		let top = content - VIEWPORT;
		Object.defineProperties(element, {
			scrollHeight: { get: () => content },
			clientHeight: { get: () => VIEWPORT },
			scrollTop: { get: () => top, set: (next: number) => { top = Math.max(0, Math.min(next, content - VIEWPORT)); } },
		});
		// Letting go of the end cancels its frame, so these frames can be cancelled.
		const cancelled = new Set<number>();
		let frame = 0;
		vi.stubGlobal('requestAnimationFrame', (fn: FrameRequestCallback) => { const id = ++frame; queueMicrotask(() => { if (!cancelled.has(id)) fn(0); }); return id; });
		vi.stubGlobal('cancelAnimationFrame', (id: number) => { cancelled.add(id); });
		let nearBottom = true;
		const follow = new MessageListScrollControl(() => element, (near) => { nearBottom = near; }, () => {});
		const { jumper } = setup();
		onReaderPlaced(element, () => follow.noteUserScroll());
		messages.set([row('a')]);
		// The streaming reply follows the end, its next line is drawn, and the jump lands, all inside one frame.
		HTMLElement.prototype.scrollIntoView = vi.fn(() => { follow.writeBottom(); content += 24; element.scrollTop = REPLY_AT; });

		jumper.jump(destination('a'));
		await vi.waitFor(() => expect(element.querySelector('[data-comment-ids]')?.classList.contains('chat-reply-mark-landed')).toBe(true));
		for (let i = 0; i < 10; i++) await Promise.resolve();

		expect(element.scrollTop).toBe(REPLY_AT);
		expect(nearBottom).toBe(false);
	});

	it('says nothing when the reply is not in the chat', async () => {
		const placed = vi.fn();
		onReaderPlaced(element, placed);
		const { jumper, loadOlder } = setup();
		loadOlder.mockImplementation(async () => { messages.set([{ ...(row('a') as object), chat_comments: [] } as never]); });

		jumper.jump(destination('a'));
		await vi.waitFor(() => expect(loadOlder).toHaveBeenCalledTimes(1));
		for (let i = 0; i < 20; i++) await Promise.resolve();

		expect(placed).not.toHaveBeenCalled();
	});
});
