import { flushSync, mount, tick, unmount } from 'svelte';
import { get } from 'svelte/store';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { activeThreadId, messages } from '$lib/stores/threads';
import { createPager } from '$lib/messagePager';
import ChatReplyJumpHost from './ChatReplyJumpHost.test.svelte';
import type { createChatReplyJumper } from './chatReplyJump';
import type { createChatCommentMargin } from './chatCommentMargin.svelte';

vi.mock('$lib/stores/attentionQueueState.svelte', () => ({ reload: vi.fn().mockResolvedValue(undefined) }));
vi.mock('$lib/stores/chatReplyAttention', async (original) => ({ ...await original<object>(), refreshChatReplyAttention: vi.fn().mockResolvedValue(undefined) }));

// The jump to a new reply in a chat wide enough for the margin column, on the real column, highlights and jump.
let host: HTMLElement;
let scroller: HTMLElement;
let component: Record<string, unknown> | null = null;
let jumper: ReturnType<typeof createChatReplyJumper>;
let margin: ReturnType<typeof createChatCommentMargin>;
/** What each jump went to, the card it is in, and the card picked at that moment. */
let scrolled: { id: string; card?: string; picked: string }[];
let fetcher: ReturnType<typeof vi.fn>;

const picked = () => host.querySelector<HTMLElement>('[data-picked]')!.dataset.picked;
const answer = (id: string, unread = true) => ({ author_kind: 'agent', user_message_id: `u-${id}`, cid: `c-${id}`, assistant_message_id: `a-${id}`, text: `Answer to ${id}`, created_at: '2026-12-01T00:01:00Z', unread });
const comment = (id: string, quote: string) => ({ id, cid: `c-${id}`, user_message_id: `u-${id}`, quote, note: `Note ${id}`, from_off: 0, to_off: quote.length, anchor_prefix: '', anchor_suffix: '', created_at: '2026-12-01T00:00:00Z', answers: [answer(id)] });
const unread = () => get(messages)[0].chat_comments!.flatMap(item => item.answers.filter(entry => entry.author_kind === 'agent' && entry.unread).map(() => item.id));
const read = () => fetcher.mock.calls.map(([url]) => String(url)).filter(url => url.endsWith('/viewed')).map(url => /comments\/c-(\w+)\/viewed/.exec(url)![1]);

beforeEach(() => {
	vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
	vi.stubGlobal('CSS', { escape: (value: string) => value });
	vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
	vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => { queueMicrotask(() => callback(0)); return 1; });
	vi.stubGlobal('cancelAnimationFrame', () => {});
	vi.stubGlobal('innerWidth', 1920);
	fetcher = vi.fn().mockResolvedValue({ ok: true, json: async () => ({}) });
	vi.stubGlobal('fetch', fetcher);
	// jsdom draws nothing; the column has a box once it is on the canvas, as a browser gives it.
	vi.spyOn(Element.prototype, 'getClientRects').mockImplementation(function (this: Element) {
		return (this.classList.contains('chat-margin') && !this.classList.contains('on-canvas') ? [] : [{}]) as unknown as DOMRectList;
	});
	vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
		return { top: 0, bottom: this.matches('.messages') ? 700 : 0 } as DOMRect;
	});
	scrolled = [];
	HTMLElement.prototype.scrollIntoView = vi.fn(function (this: HTMLElement) { scrolled.push({ id: this.dataset.commentUuid ?? this.dataset.commentIds ?? this.className, card: this.closest<HTMLElement>('[data-margin-card]')?.dataset.marginCard, picked: picked()! }); });
});

afterEach(() => {
	if (component) unmount(component as never);
	component = null;
	messages.set([]);
	host?.remove();
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
});

async function open(comments: ReturnType<typeof comment>[], column = true) {
	host = document.createElement('div');
	host.innerHTML = '<div class="canvas"><div class="messages"><div class="message assistant" data-message-id="m1"><div class="long-message-body">text more</div></div></div></div><div id="mount"></div>';
	document.body.append(host);
	scroller = host.querySelector<HTMLElement>('.messages')!;
	activeThreadId.set('thread');
	messages.set([{ id: 'm1', seq: 5, thread_id: 'thread', role: 'assistant', chat_comments: comments }] as never);
	const pager = createPager({ hasMore: false, oldestId: 'm1' });
	component = mount(ChatReplyJumpHost, { target: host.querySelector('#mount')!, props: { scroller, column, ready: (made, own) => { jumper = made; margin = own; }, port: {
		pager: () => pager, firstPageMissing: () => false, runs: () => [], loads: () => ({}), loadOlder: async () => {}, loadRun: async () => {}, element: () => scroller, generation: () => 1,
	} } });
	flushSync();
	await tick();
}

const go = (id: string) => jumper.jump({ pane: 'chat-replies', id: 'm1', seq: 5, cid: `c-${id}`, user_message_id: `u-${id}` });
async function jump(id: string) {
	const before = scrolled.length;
	go(id);
	await vi.waitFor(() => expect(scrolled.length).toBe(before + 1));
	await tick();
}
/** A jump to a comment's card: its New mark is gone to before the card is picked, since a picked card grows. */
async function jumpToCard(id: string) {
	const before = picked();
	await jump(id);
	expect(scrolled.at(-1)).toMatchObject({ card: id, picked: before });
	expect(scrolled.at(-1)!.id).toContain('ct-new');
	await vi.waitFor(() => expect(picked()).toBe(id));
}

it('picks the card of a comment whose text has left the message, goes to the card itself and reads its reply', async () => {
	await open([comment('gone', 'Gone text')]);
	const button = document.createElement('button');
	host.append(button);
	button.focus();
	await jumpToCard('gone');
	await vi.waitFor(() => expect(unread()).toEqual([]));
	expect(read()).toEqual(['gone']);
	expect(document.activeElement, 'the jump takes no focus into the card or its reply field').toBe(button);
	expect(host.querySelector('.chat-reply-landed'), 'the pick marks the card; the message body takes no mark').toBeNull();
});

it('finds each comment\'s own card when two on one message have lost their text', async () => {
	await open([comment('first', 'Gone one'), comment('second', 'Gone two')]);
	await jumpToCard('second');
	await vi.waitFor(() => expect(unread()).toEqual(['first']));
	await jumpToCard('first');
	await vi.waitFor(() => expect(unread()).toEqual([]));
});

it('reads a reply that arrived while its card was already picked', async () => {
	await open([comment('gone', 'Gone text')]);
	await jumpToCard('gone');
	await vi.waitFor(() => expect(unread()).toEqual([]));
	messages.update(rows => rows.map(row => ({ ...row, chat_comments: row.chat_comments!.map(item => ({ ...item, answers: [...item.answers, { ...answer('gone'), assistant_message_id: 'later', created_at: '2026-12-01T00:02:00Z' }] })) })) as never);
	flushSync();
	await tick();
	expect(unread(), 'a reply arriving on a picked card waits for the next press').toEqual(['gone']);
	await jumpToCard('gone');
	await vi.waitFor(() => expect(unread()).toEqual([]));
});

it('goes to the card and leaves it unpicked and unread while another comment is being written', async () => {
	await open([comment('gone', 'Gone text')]);
	margin.composer = { id: 'composer' } as never;
	await jump('gone');
	expect(scrolled.at(-1)).toMatchObject({ card: 'gone', picked: '' });
	await new Promise(resolve => setTimeout(resolve));
	expect(picked()).toBe('');
	expect(unread()).toEqual(['gone']);
});

it('still goes to the highlight while the comment\'s text is in the message', async () => {
	await open([comment('kept', 'text')]);
	await vi.waitFor(() => expect(scroller.querySelector('[data-comment-ids="kept"]')).not.toBeNull());
	await jump('kept');
	expect(scrolled.map(item => item.id)).toEqual(['kept']);
	expect(scroller.querySelector('[data-comment-ids="kept"]')!.classList.contains('chat-reply-mark-landed')).toBe(true);
	await vi.waitFor(() => expect(picked()).toBe('kept'));
});

it('goes to the thread under the message while the column is closed', async () => {
	await open([comment('gone', 'Gone text')], false);
	scroller.querySelector('[data-message-id]')!.insertAdjacentHTML('beforeend', '<div class="chat-comment-thread" tabindex="-1" data-comment-uuid="gone">the answer</div>');
	await jump('gone');
	const thread = scroller.querySelector<HTMLElement>('[data-message-id] [data-comment-uuid="gone"]')!;
	expect(scrolled).toEqual([{ id: 'gone', card: undefined, picked: '' }]);
	expect(document.activeElement).toBe(thread);
	expect(thread.classList.contains('chat-reply-landed')).toBe(true);
});
