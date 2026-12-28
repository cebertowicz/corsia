import { flushSync, mount, unmount } from 'svelte';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { messages } from '$lib/stores/threads';
import ChatScrollControl from './ChatScrollControl.svelte';

let host: HTMLElement;
let component: ReturnType<typeof mount> | null = null;
/** Where the New mark of the comment's card is; the view is 0 to 600. */
let markTop = 100;
/** What is watched for a change of size, with what to tell. */
const sized: { el: Element; tell: () => void }[] = [];

beforeEach(() => {
	markTop = 100;
	vi.stubGlobal('CSS', { escape: (value: string) => value });
	vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => { queueMicrotask(() => callback(0)); return 1; });
	vi.stubGlobal('cancelAnimationFrame', () => {});
	sized.length = 0;
	vi.stubGlobal('ResizeObserver', class { constructor(private tell: () => void) {} observe(el: Element) { sized.push({ el, tell: this.tell }); } unobserve() {} disconnect() {} });
	vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
		if (this.matches('.ct-new')) return { top: markTop, bottom: markTop + 12 } as DOMRect;
		return { top: 0, bottom: 600 } as DOMRect;
	});
	host = document.createElement('div');
	host.innerHTML = '<div class="messages"><div data-message-id="m"><div class="long-message-body">text</div></div></div><div id="mount"></div>';
	document.body.append(host);
	messages.set([{ id: 'm', seq: 1, thread_id: 't', chat_comments: [{ id: 'gone', cid: 'c', user_message_id: 'u', quote: 'gone', answers: [{ author_kind: 'agent', unread: true }] }] }] as never);
});

afterEach(() => {
	if (component) unmount(component);
	component = null;
	messages.set([]);
	host.remove();
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
});

const COLUMN = '<section class="chat-margin on-canvas"><div class="margin-card placed" style="top: 0px"><div class="chat-comment-thread" data-comment-uuid="gone"><span class="ct-new">New</span></div></div></section>';
const label = () => host.querySelector('.chat-scroll-control')?.getAttribute('aria-label') ?? null;

function open() {
	component = mount(ChatScrollControl, { target: host.querySelector('#mount')!, props: { threadId: 't', userIsNearBottom: true, onScrollToBottom: () => {}, onJumpToReply: () => {}, scroller: host.querySelector<HTMLElement>('.messages')! } });
	flushSync();
}

it.each(['there from the start', 'opened later'])('offers a reply once its card is moved out of view, with no scroll or message, in a column %s', async (when) => {
	const scroller = host.querySelector('.messages')!;
	if (when === 'there from the start') scroller.insertAdjacentHTML('beforeend', COLUMN);
	open();
	if (when === 'opened later') scroller.insertAdjacentHTML('beforeend', COLUMN);
	await new Promise(resolve => setTimeout(resolve));
	expect(label()).toBeNull();
	// The stack moves a card by its style alone.
	markTop = 900;
	host.querySelector<HTMLElement>('.margin-card')!.style.top = '800px';
	await vi.waitFor(() => expect(label()).toContain('Go to the next new reply below'));
	markTop = 100;
	host.querySelector<HTMLElement>('.margin-card')!.style.top = '0px';
	await vi.waitFor(() => expect(label()).toBeNull());
});

it('looks again when a card changes size in its place: an older reply opening above the new one moves its New mark', async () => {
	host.querySelector('.messages')!.insertAdjacentHTML('beforeend', COLUMN);
	open();
	await vi.waitFor(() => expect(sized.length).toBeGreaterThan(0));
	expect(label()).toBeNull();
	// The body opens over several frames; no class or style changes after the first.
	markTop = 900;
	await new Promise(resolve => setTimeout(resolve));
	expect(label(), 'nothing said so yet').toBeNull();
	sized.filter(({ el }) => el.matches('.margin-card')).forEach(({ tell }) => tell());
	await vi.waitFor(() => expect(label()).toContain('Go to the next new reply below'));
	expect(sized.length, 'each card is watched once').toBe(1);
});
