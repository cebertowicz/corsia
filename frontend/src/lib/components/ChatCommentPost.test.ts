import { flushSync, mount, tick, unmount } from 'svelte';
import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest';
import { activeThreadId, messages, threads } from '$lib/stores/threads';
import { workspaceModels } from '$lib/stores/models';
import { chatCommentDrafts } from '$lib/chatCommentDrafts.svelte';
import { keptCommentDrafts } from '$lib/stores/keptCommentDrafts.svelte';
import { SENDING, unsentComments } from '$lib/stores/unsentComments.svelte';
import { user } from '$lib/stores/auth';
import { connectionState } from '$lib/stores/connection';
import { unsentSends } from '$lib/chatCommentDelivery';
import { commentFailure, postChatComment, retryChatComment } from './composerSend';
import { CommentSendRefused, sendCommentReply, type ChatComment, type SendableChatComment } from '$lib/chatCommentAnchors';
import { toasts } from '$lib/stores/toast';
import { createMentionSelection } from './comments/mentionSelection';
import { onReaderPlaced } from './messageListScrollControl';
import Host from './ChatCommentSelectionPickHost.test.svelte';
import { emitProductEvent } from '$lib/product_events';

vi.mock('$lib/product_events', () => ({ emitProductEvent: vi.fn() }));
const sentEvents = () => vi.mocked(emitProductEvent).mock.calls.filter(([surface, event]) => surface === 'composer' && event === 'sent');

let host: HTMLElement;
/** What the chat brought into view, each element once per call. */
const scrolled = vi.fn<(this: HTMLElement, options?: ScrollIntoViewOptions) => void>();
let component: Record<string, unknown> | null = null;
const anchor = { from_off: 0, to_off: 4, quote: 'text', anchor_prefix: '', anchor_suffix: ' more' };
const second = { from_off: 5, to_off: 9, quote: 'more', anchor_prefix: 'text ', anchor_suffix: '' };
/** A post the test answers: the box waits on it as it waits on the server. */
function deferred() {
	let resolve!: () => void, reject!: (error: unknown) => void;
	const promise = new Promise<void>((yes, no) => { resolve = yes; reject = no; });
	return { promise, resolve, reject };
}
/** The chat's assistant messages, top to bottom, by id and rendered text. */
type Bodies = Record<string, string>;
function setup(send: (reply: SendableChatComment) => Promise<void> = () => Promise.resolve(), width = 1440, bodies: Bodies = { m1: 'text more' }) {
	vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
	vi.stubGlobal('CSS', { escape: (value: string) => value });
	vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => { callback(0); return 1; });
	vi.stubGlobal('cancelAnimationFrame', () => {});
	vi.stubGlobal('innerWidth', width);
	Object.defineProperty(Range.prototype, 'getClientRects', { value: () => [{ top: 120, bottom: 140, left: 10, right: 60 }], configurable: true });
	Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { value: scrolled, configurable: true });
	host = document.createElement('div');
	const rows = Object.entries(bodies);
	host.innerHTML = `<div class="messages">${rows.map(([id, text]) => `<div class="message assistant" data-message-id="${id}"><div class="long-message-body">${text}</div></div>`).join('')}</div><div id="mount"></div>`;
	document.body.append(host);
	activeThreadId.set('thread');
	messages.set(rows.map(([id], index) => ({ id, thread_id: 'thread', role: 'assistant', seq: index + 1, chat_comments: [] })) as never);
	component = mount(Host, { target: host.querySelector('#mount')!, props: { onSendReply: send } });
}
async function settle() { for (let i = 0; i < 3; i++) { await tick(); flushSync(); } }
async function openBox(on: { from_off: number; to_off: number } = anchor) {
	await tick();
	// A painted highlight splits the body's text, so offsets are found across its text nodes.
	const range = document.createRange();
	const walker = document.createTreeWalker(host.querySelector('.long-message-body')!, NodeFilter.SHOW_TEXT);
	for (let node = walker.nextNode() as Text | null, at = 0; node; at += node.length, node = walker.nextNode() as Text | null) {
		if (on.from_off >= at && on.from_off <= at + node.length) range.setStart(node, on.from_off - at);
		if (on.to_off >= at && on.to_off <= at + node.length) { range.setEnd(node, on.to_off - at); break; }
	}
	document.getSelection()!.removeAllRanges(); document.getSelection()!.addRange(range);
	document.dispatchEvent(new Event('selectionchange')); flushSync();
	host.querySelector<HTMLButtonElement>('.sel-comment')!.click(); flushSync(); await tick(); flushSync();
}
function type(text: string) {
	const field = host.querySelector<HTMLTextAreaElement>('[role="dialog"] textarea')!;
	field.value = text; field.dispatchEvent(new Event('input', { bubbles: true })); flushSync();
}
async function post(text = 'Keep my comment') {
	type(text);
	host.querySelector<HTMLButtonElement>('[role="dialog"] button.submit')!.click();
	await settle();
}
const box = () => host.querySelector<HTMLTextAreaElement>('[role="dialog"] textarea');
afterEach(() => {
	if (component) unmount(component as never);
	component = null; messages.set([]); activeThreadId.set(null); host?.remove();
	for (const toast of get(toasts)) toasts.dismiss(toast.id);
	vi.mocked(emitProductEvent).mockClear();
	threads.set([]); workspaceModels.set([]);
	for (const on of [anchor, second]) chatCommentDrafts.dropRoot('thread', 'm1', { ...on, quote: '', anchor_prefix: '', anchor_suffix: '' });
	keptCommentDrafts.reset(); unsentComments.reset(); localStorage.clear();
	Reflect.deleteProperty(Range.prototype, 'getClientRects'); Reflect.deleteProperty(HTMLElement.prototype, 'scrollIntoView'); scrolled.mockClear(); vi.unstubAllGlobals();
});

it('holds the text read-only while it posts, shows a refusal in the box, and closes once a retry is stored', async () => {
	const first = deferred(), again = deferred();
	setup(vi.fn().mockReturnValueOnce(first.promise).mockReturnValueOnce(again.promise));
	await openBox(); await post();
	expect(box()?.readOnly).toBe(true);
	expect(host.querySelector<HTMLButtonElement>('button.submit')?.disabled).toBe(true);
	first.reject(new CommentSendRefused('Couldn’t send this comment because the selected text changed.')); await settle();
	expect(host.querySelector('[role="alert"]')?.textContent).toContain('selected text changed');
	// The open box says it, so no toast says it again over the passage.
	expect(get(toasts)).toHaveLength(0);
	expect(box()?.value).toBe('Keep my comment');
	host.querySelector<HTMLButtonElement>('button.submit')!.click(); await settle();
	expect(chatCommentDrafts.root('thread', 'm1', anchor)?.posting).toBe(true);
	again.resolve(); await settle();
	expect(chatCommentDrafts.root('thread', 'm1', anchor)).toBeUndefined();
	expect(box()).toBeNull();
});

it('keeps a closed box\'s refusal and text for its passage, where reopening the box shows them', async () => {
	const pending = deferred();
	setup(() => pending.promise); await openBox(); await post();
	host.querySelector<HTMLButtonElement>('button.cancel')!.click(); await settle();
	expect(box()).toBeNull();
	pending.reject(new CommentSendRefused('Couldn’t send this comment because the selected text changed.')); await settle();
	await openBox();
	expect(box()?.value).toBe('Keep my comment');
	expect(host.querySelector('[role="alert"]')?.textContent).toContain('selected text changed');
});

it('keeps a refused draft for its passage while another chat is showing', async () => {
	const pending = deferred();
	const stored = chatCommentDrafts.postRoot('thread', 'm1', anchor, 'keep this', () => pending.promise);
	activeThreadId.set('other');
	pending.reject(new CommentSendRefused('The selected text changed.'));
	expect(await stored).toBe(false);
	expect(chatCommentDrafts.root('thread', 'm1', anchor)).toMatchObject({ text: 'keep this', error: 'The selected text changed.' });
});

// An unclassified application failure is refused, keeping the text and showing the existing generic sentence.
it('keeps the text and shows the refusal for a failure nobody named', async () => {
	user.set({ id: 'person-1', name: 'person-1' });
	setup(() => Promise.reject(new Error('socket closed'))); await openBox(); await post();
	expect(host.querySelector('[role="alert"]')?.textContent).toContain('Couldn’t send this comment. Try again.');
	expect(chatCommentDrafts.root('thread', 'm1', anchor)?.text).toBe('Keep my comment');
});

it('shows a refused post\'s own cause', async () => {
	setup(() => Promise.reject(new CommentSendRefused('Couldn’t send this comment because CORSIA is restarting after an update. Your comment stays here; try again once CORSIA is back.')));
	await openBox(); await post();
	expect(host.querySelector('[role="alert"]')?.textContent).toContain('CORSIA is restarting after an update');
});

it('keeps one passage\'s text and failure off another passage of the same message', async () => {
	setup(() => Promise.reject(new Error('socket closed'))); await openBox(); await post('On the first passage');
	host.querySelector<HTMLButtonElement>('button.cancel')!.click(); await settle();
	await openBox(second);
	expect(box()?.value).toBe('');
	expect(host.querySelector('[role="alert"]')).toBeNull();
	expect(host.querySelector<HTMLButtonElement>('button.submit')?.textContent).toBe('Comment');
});

it('keeps the passage\'s text when Escape closes the box', async () => {
	setup(); await openBox();
	type('Typed, then Escape');
	box()!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })); await settle();
	expect(chatCommentDrafts.root('thread', 'm1', anchor)?.text).toBe('Typed, then Escape');
	await openBox();
	expect(box()?.value).toBe('Typed, then Escape');
});

it('lets Cancel drop the passage\'s text and failure', async () => {
	setup(() => Promise.reject(new Error('socket closed'))); await openBox(); await post();
	host.querySelector<HTMLButtonElement>('button.cancel')!.click(); await settle();
	expect(chatCommentDrafts.root('thread', 'm1', anchor)).toBeUndefined();
	await openBox();
	expect(box()?.value).toBe('');
	expect(host.querySelector('[role="alert"]')).toBeNull();
});

it('closes only its own box when an earlier post is stored', async () => {
	const first = deferred();
	setup(() => first.promise); await openBox(); await post('First passage');
	host.querySelector<HTMLButtonElement>('button.cancel')!.click(); await settle();
	await openBox(second);
	expect(box()?.value).toBe('');
	expect(box()?.readOnly).toBe(false);
	type('Second passage');
	first.resolve(); await settle();
	expect(box()?.value).toBe('Second passage');
});

// The real post: the server route stores it, and its answer is the comment's thread, on the row it is on.
it('posts to the chat comment route and shows the stored comment in its thread, never as a chat row', async () => {
	const stored = { id: 'c1', cid: 'cid-1', user_message_id: 'input-row', quote: 'text', note: 'Keep my comment', from_off: 0, to_off: 4, anchor_prefix: '', anchor_suffix: ' more', created_at: '2026-11-12T00:00:00Z', delivery_state: 'queued', delivery_error: null, answers: [] };
	const fetchMock = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => ({ ok: true, json: async () => ({ message_id: 'input-row', delivery_state: 'queued', delivery_error: null, messages: [{ id: 'm1', role: 'assistant', chat_comments: [stored] }] }) }));
	setup(reply => postChatComment(reply, 'thread', false, true));
	vi.stubGlobal('fetch', fetchMock);
	await openBox(); await post();
	expect(fetchMock).toHaveBeenCalledTimes(1);
	const [url, init] = fetchMock.mock.calls[0];
	expect(String(url)).toBe('/api/threads/thread/chat-comments');
	const body = JSON.parse(String(init?.body));
	expect(body).toMatchObject({ comment: { seq: 1, from_off: 0, to_off: 4, quote: 'text', note: 'Keep my comment' } });
	expect(typeof body.input_id).toBe('string');
	await vi.waitFor(() => { flushSync(); expect(box()).toBeNull(); });
	expect(get(messages).map(row => [row.id, row.role])).toEqual([['m1', 'assistant']]);
	expect(get(messages)[0].chat_comments).toEqual([stored]);
});

// The box speaks only in the comment's own words: prose written for another surface never reaches it.
it('keeps the text with the generic sentence and its reference when the route names no known cause', async () => {
	vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 409, json: async () => ({ detail: 'This chat can’t take input now. Your message stays in the composer.', reference: 'ref-7' }) })));
	setup(reply => postChatComment(reply, 'thread', false, true));
	await openBox(); await post();
	expect(host.querySelector('[role="alert"]')?.textContent).toBe('Couldn’t send this comment. Try again. Reference: ref-7');
	expect(box()?.value).toBe('Keep my comment');
	expect(get(messages).map(row => row.id)).toEqual(['m1']);
});

it('sends the same request again on its own when the first press got no answer, so the server stores one comment', async () => {
	const ok = { ok: true, json: async () => ({ messages: [] }) };
	const fetchMock = vi.fn().mockRejectedValueOnce(new TypeError('network down')).mockResolvedValueOnce(ok);
	vi.stubGlobal('fetch', fetchMock);
	user.set({ id: 'person-1', name: 'person-1' });
	setup(reply => postChatComment(reply, 'thread', false, true));
	await openBox(); await post('Sent twice, stored once');
	await vi.waitFor(() => { flushSync(); expect(host.querySelector<HTMLButtonElement>('button.submit')?.textContent).toBe(SENDING); });
	expect(host.querySelector('[role="alert"]')).toBeNull();
	// The next trigger (the chat opened again, the connection back, a return to the app) sends it with no press.
	unsentComments.open(chatCommentDrafts.rootKey('thread', 'm1', anchor)); await unsentComments.settled();
	await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
	const [first, again] = fetchMock.mock.calls.map(call => JSON.parse(String((call[1] as RequestInit).body)));
	// The server stores one input per id, so the retry is the same request: one id, the same words and place. Only the box's own per-press comment id differs, which the route never reads.
	expect(again.input_id).toBe(first.input_id);
	expect({ ...again.comment, id: null }).toEqual({ ...first.comment, id: null });
	// One comment stored, so one composer 'sent' record: the press that got no answer is not counted.
	await vi.waitFor(() => { flushSync(); expect(box()).toBeNull(); });
	expect(sentEvents()).toHaveLength(1);
	expect(sentEvents()[0][2]).toMatchObject({ thread_id: 'thread', comment_count: 1, reply_count: 0 });
});

it('posts a new draft of the same words under its own new id, not under the id of an earlier press that failed', async () => {
	const fail = { ok: false, status: 500, json: async () => ({}) };
	const ok = { ok: true, json: async () => ({ messages: [] }) };
	const fetchMock = vi.fn().mockResolvedValueOnce(fail).mockResolvedValueOnce(ok);
	vi.stubGlobal('fetch', fetchMock);
	user.set({ id: 'person-1', name: 'person-1' });
	setup(reply => postChatComment(reply, 'thread', false, true));
	await openBox(); await post('Same words');
	await vi.waitFor(() => { flushSync(); expect(host.querySelector<HTMLButtonElement>('button.submit')?.textContent).toBe('Retry'); });
	host.querySelector<HTMLButtonElement>('button.cancel')!.click(); await settle();
	// The person starts over on the same passage with the same words: a new draft, so a new input.
	await openBox(); await post('Same words');
	await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
	const [first, second] = fetchMock.mock.calls.map(call => JSON.parse(String((call[1] as RequestInit).body)).input_id);
	expect(first).toBeTruthy();
	expect(second).toBeTruthy();
	expect(second).not.toBe(first);
});

it('posts the comment as the input its kept draft’s client id names, again on the same id after a reload', async () => {
	const ok = { ok: true, json: async () => ({ messages: [] }) };
	const fetchMock = vi.fn().mockRejectedValueOnce(new TypeError('network down')).mockResolvedValueOnce(ok);
	vi.stubGlobal('fetch', fetchMock);
	user.set({ id: 'person-1', name: 'person-1' });
	setup(reply => postChatComment(reply, 'thread', false, true));
	await openBox(); await post('Posted under one id');
	await vi.waitFor(() => { flushSync(); expect(host.querySelector<HTMLButtonElement>('button.submit')?.textContent).toBe(SENDING); });
	// Read as the device holds it, so the leg asks only what a person's restart would find.
	const onDevice = Array.from({ length: localStorage.length }, (_, index) => localStorage.key(index)!).filter(name => name.startsWith('corsia:commentDraft:v1:'))
		.map(name => JSON.parse(localStorage.getItem(name)!) as { body: string; clientId?: string });
	expect(onDevice).toHaveLength(1);
	const kept = onDevice[0];
	expect(kept.clientId).toBeTruthy();
	// Opened again, the chat sends its pressed comment on its own: no press.
	relaunch(1440, reply => postChatComment(reply, 'thread', false, true));
	await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
	expect(fetchMock.mock.calls.map(call => JSON.parse(String((call[1] as RequestInit).body)).input_id)).toEqual([kept.clientId, kept.clientId]);
});

it('posts a reply as the input the person’s own id names', async () => {
	const sent: ChatComment[] = [];
	const message = { id: 'm1', seq: 3 };
	const stored = { id: 'c', cid: 'c1', user_message_id: 'u1', from_off: 0, to_off: 4, quote: 'text', anchor_prefix: '', anchor_suffix: '' } as never;
	await sendCommentReply(message, stored, 'A reply', async reply => { sent.push(reply); }, 'kept-id');
	expect(sent[0]).toMatchObject({ note: 'A reply', root_cid: 'c1', input_id: 'kept-id' });
});

it('counts no composer send for a post the server refuses', async () => {
	vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 400, json: async () => ({ detail: 'comment_not_sent' }) })));
	setup(reply => postChatComment(reply, 'thread', false, true));
	await openBox(); await post();
	await vi.waitFor(() => { flushSync(); expect(host.querySelector('[role="alert"]')).not.toBeNull(); });
	host.querySelector<HTMLButtonElement>('[role="dialog"] button.submit')!.click(); await settle();
	await vi.waitFor(() => { flushSync(); expect(host.querySelector<HTMLButtonElement>('button.submit')?.textContent).toBe('Retry'); });
	expect(sentEvents()).toEqual([]);
});

// Each known cause has its own sentence; a deleted chat or a gone quote offers no Retry since no press can get past
// it. Any other failure, a malformed post included, keeps the generic sentence with Retry and the reference it is
// logged under; a known cause's sentence carries none.
it.each([
	['chat_not_found', 'This chat is deleted, so this comment couldn’t be sent. Your text stays here to copy.', false],
	['comment_quote_gone', 'The text this comment quotes isn’t in the chat, so this comment couldn’t be sent. Your text stays here to copy.', false],
	['comment_model_cap', 'This chat’s model has too small a context window to answer, so this comment couldn’t be sent. Choose another model, then try again.', true],
	['comment_check_failed', 'Couldn’t send this comment. Try again. Reference: ref-1', true],
	['comment_not_stored', 'Couldn’t send this comment. Try again. Reference: ref-1', true],
	['comment_missing', 'Couldn’t send this comment. Try again. Reference: ref-1', true],
	['comment_not_sent', 'Couldn’t send this comment. Try again. Reference: ref-1', true],
])('keeps the text with the sentence for %s', async (detail, sentence, retry) => {
	vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 404, json: async () => ({ detail, reference: 'ref-1' }) })));
	setup(reply => postChatComment(reply, 'thread', false, true));
	await openBox(); await post();
	expect(host.querySelector('[role="alert"]')?.textContent).toBe(sentence);
	expect(box()?.value).toBe('Keep my comment');
	await vi.waitFor(() => { flushSync(); expect(host.querySelector('[role="dialog"] button.submit')?.textContent ?? null).toBe(retry ? 'Retry' : null); });
	expect(host.querySelector('[role="dialog"] button.cancel')?.textContent).toBe('Cancel');
	expect(host.querySelector('[role="dialog"]')?.textContent).toContain('text');
});

// A Retry's toast names the same causes; only the box keeps the text, so no toast line says it does.
it.each([
	['chat_not_found', 'comment', 'This chat is deleted, so this comment couldn’t be retried.'],
	['chat_not_found', 'reply', 'This chat is deleted, so this reply couldn’t be retried.'],
	['comment_quote_gone', 'comment', 'The text this comment quotes isn’t in the chat, so this comment couldn’t be retried.'],
	['comment_model_cap', 'reply', 'This chat’s model has too small a context window to answer, so this reply couldn’t be retried. Choose another model, then try again.'],
	['comment_not_retryable', 'comment', 'Couldn’t retry this comment. Try again. Reference: ref-2'],
	['comment_not_sent', 'reply', 'Couldn’t retry this reply. Try again. Reference: ref-2'],
] as const)('says why a Retry refused with %s did not send the %s', async (detail, noun, sentence) => {
	vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 409, json: async () => ({ detail, reference: 'ref-2' }) })));
	await retryChatComment('thread', 'input-row', noun);
	expect(get(toasts).map(toast => toast.message)).toEqual([sentence]);
});

it('says a Retry that got no answer failed, with no reference to give', async () => {
	vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('network down'); }));
	await retryChatComment('thread', 'input-row', 'comment');
	expect(get(toasts).map(toast => toast.message)).toEqual(['Couldn’t retry this comment. Try again.']);
});

// The model's details let the person raise the window only for an external server's model, a harness's or oMLX's.
it.each([
	[{ id: 'local', litellm_model: 'external@server/model', provider: 'external' }, true],
	[{ id: 'local', litellm_model: 'claude-code/sonnet', provider: 'anthropic', runs_on: [{ selected: true }] }, true],
	[{ id: 'local', litellm_model: 'omlx/model', provider: 'omlx' }, true],
	[{ id: 'local', litellm_model: 'openai/gpt', provider: 'openai' }, false],
])('points to the model’s details for a too-small window only where they can raise it (%o)', (row, editable) => {
	workspaceModels.set([row] as never);
	threads.set([{ id: 'thread', model: 'local' }] as never);
	const next = editable ? 'Choose another model or raise its context window in the model’s details, then try again.' : 'Choose another model, then try again.';
	expect(commentFailure('comment_model_cap', null, 'comment', 'sent', 'thread')).toEqual({
		text: `This chat’s model has too small a context window to answer, so this comment couldn’t be sent. ${next}`, final: false,
	});
});

// After a refusal no press can get past, the comment keeps its label but loses the Retry it can't honour;
// one it can still retry keeps it.
it.each([
	['chat_not_found', null],
	['comment_quote_gone', null],
	['comment_not_sent', 'Retry'],
])('takes the Retry away after a Retry refused with %s only when no press can get past it', async (detail, retry) => {
	const id = `retried-${detail}`;
	const failed = { id: 'c1', cid: 'cid-1', user_message_id: id, quote: 'text', note: 'n', from_off: 0, to_off: 4, anchor_prefix: '', anchor_suffix: '', created_at: '2026-11-12T00:00:00Z', delivery_state: 'failed', delivery_error: 'x', answers: [] };
	expect(unsentSends(failed as never)[0].retry?.label).toBe('Retry');
	vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 404, json: async () => ({ detail, reference: 'ref-3' }) })));
	await retryChatComment('thread', id, 'comment');
	const [send] = unsentSends(failed as never);
	expect([send.delivery.failed, send.retry?.label ?? null]).toEqual([true, retry]);
});

// A comment another device already cancelled is no failure: the Retry's answer re-renders it in that state.
it('shows a Retry answered with a cancelled comment in that state, with no error', async () => {
	const cancelled = { id: 'c1', cid: 'cid-1', user_message_id: 'input-row', quote: 'text', note: 'Keep my comment', from_off: 0, to_off: 4, anchor_prefix: '', anchor_suffix: ' more', created_at: '2026-11-12T00:00:00Z', delivery_state: 'cancelled', delivery_error: null, answers: [] };
	messages.set([{ id: 'm1', thread_id: 'thread', role: 'assistant', seq: 1, chat_comments: [] }] as never);
	vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ message_id: 'input-row', delivery_state: 'cancelled', delivery_error: null, messages: [{ id: 'm1', role: 'assistant', chat_comments: [cancelled] }] }) })));
	await retryChatComment('thread', 'input-row', 'comment');
	expect(get(toasts)).toEqual([]);
	expect(get(messages)[0].chat_comments).toEqual([cancelled]);
});

/** The app is left and opened again over the same device storage: nothing of the page is kept. */
function relaunch(width: number, send?: (reply: SendableChatComment) => Promise<void>) {
	unmount(component as never); component = null; host.remove();
	keptCommentDrafts.reset(); unsentComments.reset(); user.set({ id: 'person-1', name: 'person-1' });
	setup(send, width);
}

// The one composer is drawn in the margin column (wide, column up), a popover (wide, no column) or the phone's drawer; the last two are drawn outside the host.
const typedBox = () => document.querySelector<HTMLTextAreaElement>('[role="dialog"] textarea');
const keptEntries = () => Array.from({ length: localStorage.length }, (_, index) => localStorage.key(index)!).filter(name => name.startsWith('corsia:commentDraft:v1:'));
it.each([['the margin column', 1440, false], ['the popover', 1440, true], ['the phone drawer', 393, false]] as const)('a comment typed in %s and not sent is in the box again after a reload', async (_where, width, popover) => {
	user.set({ id: 'person-1', name: 'person-1' });
	setup(undefined, width);
	if (popover) host.querySelector<HTMLButtonElement>('[data-toggle-margin]')!.click();
	await openBox();
	const field = typedBox()!;
	field.value = 'A comment I did not send'; field.dispatchEvent(new Event('input', { bubbles: true })); flushSync();
	expect(keptEntries()).toHaveLength(1);
	relaunch(width);
	if (popover) host.querySelector<HTMLButtonElement>('[data-toggle-margin]')!.click();
	await openBox();
	expect(typedBox()?.value).toBe('A comment I did not send');
});

// A chat opened with kept comments in it: every pressed one goes, and one box opens on its passage (QC1-QC3).
describe('a chat opened with kept comments in it', () => {
	const lower = { from_off: 0, to_off: 5, quote: 'other', anchor_prefix: '', anchor_suffix: ' words' };
	const twoMessages = { m1: 'text more', m2: 'other words' };
	type Chat = { messageId: string; seq: number; anchor: typeof anchor };
	const upperAt: Chat = { messageId: 'm1', seq: 1, anchor };
	const lowerAt: Chat = { messageId: 'm2', seq: 2, anchor: lower };
	/** Typed on its passage, as the box keeps it; pressed, with where its post goes, as the box's Comment keeps it. */
	function kept(at: Chat, body: string, pressed: boolean): string {
		chatCommentDrafts.setRoot('thread', at.messageId, at.anchor, body);
		const key = chatCommentDrafts.rootKey('thread', at.messageId, at.anchor);
		if (pressed) keptCommentDrafts.claim(key, body, keptCommentDrafts.get(key)!.mentionSelection, undefined, { chat: { threadId: 'thread', messageId: at.messageId, seq: at.seq, ...at.anchor } });
		return key;
	}
	/** The chat route's posts, answered by `answer` (stored, by default). */
	function chatRoute(answer: () => Promise<unknown> = async () => ({ ok: true, json: async () => ({ messages: [] }) })) {
		const fetchMock = vi.fn(async (url: string, _init?: RequestInit) => String(url).includes('/chat-comments') ? answer() : { ok: true, json: async () => ({}) });
		vi.stubGlobal('fetch', fetchMock);
		return () => fetchMock.mock.calls.filter(([url]) => String(url).includes('/chat-comments')).map(([, init]) => JSON.parse(String(init?.body)) as { input_id: string; comment: { note: string; seq: number } });
	}
	const send = (reply: SendableChatComment) => postChatComment(reply, 'thread', false, true);
	beforeEach(() => { user.set({ id: 'person-1', name: 'person-1' }); });
	afterEach(() => { chatCommentDrafts.dropRoot('thread', 'm2', lower); });

	it('opens a pressed comment on its passage reading Sending…, brings it into view, and closes once it posts', async () => {
		let answer!: () => void;
		const posts = chatRoute(() => new Promise(resolve => { answer = () => resolve({ ok: true, json: async () => ({ messages: [] }) }); }));
		const key = kept(upperAt, 'Pressed before the reload', true);
		const { clientId } = keptCommentDrafts.get(key)!;
		const placed = vi.fn();
		scrolled.mockImplementationOnce(() => { onReaderPlaced(host.querySelector<HTMLElement>('.messages')!, placed); });
		setup(send); await settle();
		expect(placed).toHaveBeenCalledTimes(1); // so following the newest message can't take the passage out of view
		expect(box()?.value).toBe('Pressed before the reload');
		expect(host.querySelector<HTMLButtonElement>('button.submit')?.textContent).toBe(SENDING);
		const pending = host.querySelector<HTMLElement>('.cm-comment-pending');
		expect(pending?.textContent).toBe('text');
		expect(scrolled.mock.contexts).toEqual([pending]);
		await vi.waitFor(() => expect(posts()).toHaveLength(1));
		answer(); await unsentComments.settled();
		await vi.waitFor(() => { flushSync(); expect(box()).toBeNull(); });
		expect(posts().map(post => post.input_id)).toEqual([clientId]);
		expect(keptCommentDrafts.get(key)).toBeUndefined();
	});

	it('opens a typed comment on its passage with its words, and sends nothing', async () => {
		const posts = chatRoute();
		kept(upperAt, 'Typed, never pressed', false);
		setup(send); await settle();
		expect(box()?.value).toBe('Typed, never pressed');
		expect(host.querySelector<HTMLButtonElement>('button.submit')?.textContent).toBe('Comment');
		await unsentComments.settled();
		expect(posts()).toEqual([]);
	});

	it('opens the pressed comment over a typed one further down', async () => {
		chatRoute(() => new Promise(() => {}));
		kept(upperAt, 'Pressed, higher up', true);
		kept(lowerAt, 'Typed, further down', false);
		setup(send, 1440, twoMessages); await settle();
		expect(box()?.value).toBe('Pressed, higher up');
	});

	it('with two pressed, opens the lower one, and posts each exactly once', async () => {
		let open = true;
		const held: (() => void)[] = [];
		const posts = chatRoute(() => new Promise(resolve => {
			const stored = () => resolve({ ok: true, json: async () => ({ messages: [] }) });
			if (open) held.push(stored); else stored();
		}));
		const upper = kept(upperAt, 'Pressed, higher up', true), below = kept(lowerAt, 'Pressed, further down', true);
		const ids = [keptCommentDrafts.get(upper)!.clientId, keptCommentDrafts.get(below)!.clientId];
		setup(send, 1440, twoMessages); await settle();
		expect(box()?.value).toBe('Pressed, further down');
		open = false;
		for (const stored of held.splice(0)) stored();
		await unsentComments.settled();
		// One at a time, each under its own id, once; a later trigger finds nothing left to send.
		unsentComments.open(upper); unsentComments.open(below); await unsentComments.settled();
		expect(posts().map(post => post.input_id).sort()).toEqual([...ids].sort());
		expect(keptCommentDrafts.get(upper)).toBeUndefined();
		expect(keptCommentDrafts.get(below)).toBeUndefined();
		await vi.waitFor(() => { flushSync(); expect(box()).toBeNull(); });
	});

	it('opens one whose passage no longer reads as kept at its message, on no text, with why and Cancel, and sends nothing', async () => {
		const posts = chatRoute();
		const key = kept(upperAt, 'Its passage changed', true);
		setup(send, 1440, { m1: 'rewritten text' }); await settle();
		expect(box()?.value).toBe('Its passage changed');
		expect(host.querySelector('[role="alert"]')?.textContent).toBe(commentFailure('comment_quote_gone', null, 'comment', 'sent', 'thread').text);
		expect(host.querySelector('[role="dialog"] button.submit')).toBeNull();
		expect(host.querySelector('.cm-comment-pending')).toBeNull();
		await unsentComments.settled();
		expect(posts()).toEqual([]);
		expect(keptCommentDrafts.get(key)?.send).toBeUndefined();
		host.querySelector<HTMLButtonElement>('[role="dialog"] button.cancel')!.click(); await settle();
		expect(box()).toBeNull();
		expect(keptCommentDrafts.get(key)).toBeUndefined();
	});

	// Its passage no longer reads as kept, but its post is out already (the connection came up first): the server settles it.
	describe('one whose passage no longer reads as kept, with its post already out', () => {
		const refusal = () => host.querySelector('[role="alert"]');
		/** Pressed on m1, its post asked for before the chat is drawn, as the connection coming up asks for it. */
		async function outThenDrawn(answer: () => Promise<unknown>) {
			const posts = chatRoute(answer);
			const key = kept(upperAt, 'Its passage changed', true);
			unsentComments.open(key);
			await vi.waitFor(() => expect(posts()).toHaveLength(1));
			setup(send, 1440, { m1: 'rewritten text' }); await settle();
			return { posts, key };
		}

		it('opens unplaced reading Sending…, never shows a refusal, posts once and closes when the server takes it', async () => {
			let take!: () => void;
			const { posts, key } = await outThenDrawn(() => new Promise(resolve => { take = () => resolve({ ok: true, json: async () => ({ messages: [] }) }); }));
			const { clientId } = keptCommentDrafts.get(key)!;
			expect(box()?.value).toBe('Its passage changed');
			expect(host.querySelector<HTMLButtonElement>('[role="dialog"] button.submit')?.textContent).toBe(SENDING);
			expect(host.querySelector('.cm-comment-pending')).toBeNull();
			expect(refusal()).toBeNull();
			take();
			await vi.waitFor(() => { flushSync(); expect(refusal()).toBeNull(); expect(box()).toBeNull(); });
			await unsentComments.settled(); await settle();
			expect(refusal()).toBeNull();
			expect(posts().map(post => post.input_id)).toEqual([clientId]);
			expect(keptCommentDrafts.get(key)).toBeUndefined();
		});

		it('shows the server’s refusal once, keeps the words, and stores nothing when its quote is gone', async () => {
			let refuse!: () => void;
			const { posts, key } = await outThenDrawn(() => new Promise(resolve => {
				refuse = () => resolve({ ok: false, status: 400, json: async () => ({ detail: 'comment_quote_gone', reference: 'ref-q' }) });
			}));
			expect(refusal()).toBeNull();
			// jsdom lays nothing out, so the open box is taken as on screen, as the browser leg finds it.
			const shown = vi.spyOn(keptCommentDrafts, 'onScreen').mockReturnValue(true);
			onTestFinished(() => shown.mockRestore());
			refuse(); await unsentComments.settled(); await settle();
			expect(host.querySelectorAll('[role="alert"]')).toHaveLength(1);
			expect(refusal()?.textContent).toContain('The text this comment quotes isn’t in the chat');
			expect(get(toasts)).toHaveLength(0);
			expect(box()?.value).toBe('Its passage changed');
			expect(keptCommentDrafts.get(key)?.send).toBeUndefined();
			unsentComments.open(key); await unsentComments.settled();
			expect(posts()).toHaveLength(1);
		});
	});

	// The person pressed Comment, left, and came back while that press's own post is out: only the server's answer settles
	// it, and the box opened since closes once it is stored, as the box that pressed would have.
	describe('one pressed in a box that was left, its own post still out', () => {
		const words = 'Pressed, then left';
		const submit = () => host.querySelector<HTMLButtonElement>('[role="dialog"] button.submit');
		const refusal = () => host.querySelector('[role="alert"]')?.textContent;
		/** Press Comment and leave with the post out; `back` opens the chat again, its message now reading `text`. */
		async function left(text: string) {
			const out: Record<'stored' | 'refused' | 'lost', () => void>[] = [];
			const posts = chatRoute(() => new Promise((resolve, reject) => out.push({
				stored: () => resolve({ ok: true, json: async () => ({ messages: [] }) }),
				refused: () => resolve({ ok: false, status: 400, json: async () => ({ detail: 'comment_quote_gone' }) }),
				lost: () => reject(new TypeError('Failed to fetch')),
			})));
			async function answer(how: 'stored' | 'refused' | 'lost') {
				for (let pass = 0; pass < 3; pass++) { for (const post of out.splice(0)) post[how](); await settle(); }
				await unsentComments.settled(); await settle();
			}
			const key = chatCommentDrafts.rootKey('thread', 'm1', anchor);
			setup(send); await openBox(); await post(words);
			expect(posts()).toHaveLength(1);
			unmount(component as never); component = null; host.remove();
			return { posts, key, out, answer, back: async () => { setup(send, 1440, { m1: text }); await settle(); } };
		}

		for (const [passage, text] of [['on its passage', 'text more'], ['with its passage changed', 'rewritten words']]) {
			it(`${passage}, shows no refusal before the answer and closes once it is stored`, async () => {
				const { posts, key, back, answer } = await left(text); await back();
				expect(box()?.value).toBe(words);
				expect(submit()?.disabled).toBe(true);
				expect(refusal()).toBeUndefined();
				await answer('stored');
				await vi.waitFor(() => { flushSync(); expect(box()).toBeNull(); });
				expect(keptCommentDrafts.get(key)).toBeUndefined();
				expect(new Set(posts().map(sent => sent.input_id)).size).toBe(1);
			});

			it(`${passage}, says why once the server refuses it, and keeps the words`, async () => {
				const { key, back, answer } = await left(text); await back();
				expect(refusal()).toBeUndefined();
				await answer('refused');
				expect(refusal()).toBe(commentFailure('comment_quote_gone', null, 'comment', 'sent', 'thread').text);
				expect(box()?.value).toBe(words);
				expect(keptCommentDrafts.get(key)?.body).toBe(words);
			});

			it(`${passage}, Cancel before the answer only closes the box: a refusal still has the words`, async () => {
				const { key, back, answer } = await left(text); await back();
				host.querySelector<HTMLButtonElement>('[role="dialog"] button.cancel')!.click(); await settle();
				expect(box()).toBeNull();
				await answer('refused');
				expect(keptCommentDrafts.get(key)?.body).toBe(words);
			});
		}

		// Its second try is stored first and its box closes; the press's own answer comes after that, and is not about what is typed now.
		for (const late of ['stored', 'refused', 'lost'] as const) for (const when of ['after', 'before', 'as the box opens, before'] as const) {
			it(`stored by its second try, its first answer (${late}) arriving ${when} new words are typed there leaves those words and says nothing`, async () => {
				const { key, out, back } = await left('text more'); await back();
				expect(out).toHaveLength(2);
				out[1].stored(); await settle(); await unsentComments.settled(); await settle();
				await vi.waitFor(() => { flushSync(); expect(box()).toBeNull(); });
				if (when === 'before') { out[0][late](); await settle(); await settle(); }
				await openBox();
				if (when === 'as the box opens, before') { out[0][late](); await settle(); await settle(); expect(box()).not.toBeNull(); }
				type('New words');
				if (when === 'after') { out[0][late](); await settle(); await settle(); }
				expect(keptCommentDrafts.get(key)?.body).toBe('New words');
				expect(box()?.value).toBe('New words');
				expect(refusal()).toBeUndefined();
			});
		}

		it('with its passage changed and its answer lost, goes again rather than being refused here: the server may hold it', async () => {
			const { posts, back, answer } = await left('rewritten words');
			await answer('lost');
			await back();
			expect(submit()?.textContent).toBe(SENDING);
			expect(refusal()).toBeUndefined();
			await answer('stored');
			await vi.waitFor(() => { flushSync(); expect(box()).toBeNull(); });
			expect(new Set(posts().map(sent => sent.input_id)).size).toBe(1);
		});
	});

	it('one whose passage no longer reads as kept, opened with its post not out, is refused here and never goes, even once connected', async () => {
		const posts = chatRoute();
		const key = kept(upperAt, 'Its passage changed', true);
		connectionState.set('disconnected');
		setup(send, 1440, { m1: 'rewritten text' }); await settle();
		expect(host.querySelector('[role="alert"]')?.textContent).toBe(commentFailure('comment_quote_gone', null, 'comment', 'sent', 'thread').text);
		connectionState.set('connected'); await unsentComments.settled(); await settle();
		expect(posts()).toEqual([]);
		expect(keptCommentDrafts.get(key)?.send).toBeUndefined();
		expect(box()?.value).toBe('Its passage changed');
	});

	it('opens one kept on a table cell on that cell’s words', async () => {
		chatRoute(() => new Promise(() => {}));
		const cell = { from_off: 13, to_off: 19, quote: 'Friday', anchor_prefix: 'TaskDueLaunch', anchor_suffix: 'ReviewMonday' };
		kept({ messageId: 'm1', seq: 1, anchor: cell }, 'On the launch date', true);
		setup(send, 1440, { m1: '<table><tr><td>Task</td><td>Due</td></tr><tr><td>Launch</td><td>Friday</td></tr><tr><td>Review</td><td>Monday</td></tr></table>' });
		await settle();
		expect(box()?.value).toBe('On the launch date');
		expect(host.querySelector('td .cm-comment-pending')?.textContent).toBe('Friday');
		chatCommentDrafts.dropRoot('thread', 'm1', cell);
	});

	it('one kept before its passage was, whose offsets no longer read its pressed quote, opens unplaced and sends nothing', async () => {
		const posts = chatRoute();
		// An older version kept the text and offsets only; its press kept the quote.
		const key = chatCommentDrafts.rootKey('thread', 'm1', anchor), tags = createMentionSelection('Kept before places');
		keptCommentDrafts.keepReply(key, 'Kept before places', tags);
		keptCommentDrafts.claim(key, 'Kept before places', tags, undefined, { chat: { threadId: 'thread', messageId: 'm1', seq: 1, ...anchor } });
		setup(send, 1440, { m1: 'next more' }); await settle();
		expect(box()?.value).toBe('Kept before places');
		expect(host.querySelector('[role="alert"]')?.textContent).toBe(commentFailure('comment_quote_gone', null, 'comment', 'sent', 'thread').text);
		expect(host.querySelector('.cm-comment-pending')).toBeNull();
		await unsentComments.settled();
		expect(posts()).toEqual([]);
		expect(keptCommentDrafts.get(key)?.send).toBeUndefined();
		keptCommentDrafts.forget(key);
	});

	it('a pressed reply going on its own draws its comment’s highlight as sending', async () => {
		chatRoute(() => new Promise(() => {}));
		const key = chatCommentDrafts.replyKey('one'), tags = createMentionSelection('Agreed, Monday works');
		keptCommentDrafts.keepReply(key, 'Agreed, Monday works', tags);
		keptCommentDrafts.claim(key, 'Agreed, Monday works', tags, undefined, { chat: { threadId: 'thread', messageId: 'm1', seq: 1, ...anchor, root_user_message_id: 'u1', root_cid: 'c1' } });
		setup(send);
		messages.set([{ id: 'm1', thread_id: 'thread', role: 'assistant', seq: 1, chat_comments: [
			{ id: 'one', cid: 'c1', user_message_id: 'u1', ...anchor, note: 'Why?', created_at: '2026-11-26T00:00:00Z', answers: [] },
		] }] as never);
		await settle();
		await vi.waitFor(() => { flushSync(); expect(host.querySelector('[data-comment-ids="one"]')?.getAttribute('aria-label')).toMatch(/^Your reply on .* is sending\.$/); });
		expect(host.querySelector('[data-comment-ids="one"]')?.classList.contains('cm-comment-pending')).toBe(true);
		keptCommentDrafts.forget(key);
	});

	it('with no kept comment, opens no box and moves nothing into view', async () => {
		chatRoute();
		setup(send, 1440, twoMessages); await settle();
		expect(box()).toBeNull();
		expect(scrolled).not.toHaveBeenCalled();
	});
});
