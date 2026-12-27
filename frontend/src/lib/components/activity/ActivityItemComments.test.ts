import { flushSync, mount, tick, unmount } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ActivityQueueItem, ActivityTaskDetail } from '$lib/api/activityQueue';
import type { DecisionDetail } from '$lib/api/attentionQueue';
import type { ChatComment } from '$lib/chatCommentTypes';
import { activityFrameItems, activityItem, activityQueueBody, activitySource } from '$lib/__tests__/fixtures/attentionQueue';

// The person comments on a task or a decision by selecting its words, with the chat's own comment parts. Here the server
// is a stub that keeps one set of threads, and events reach the page as the live connection hands them over.

const { heard, on, mutate, answerDecision, follow } = vi.hoisted(() => {
	const heard = new Map<string, Set<(frame?: unknown) => void>>();
	const on = (event: string, handler: (frame?: unknown) => void) => {
		heard.set(event, (heard.get(event) ?? new Set()).add(handler));
		return () => heard.get(event)?.delete(handler);
	};
	return { heard, on, mutate: vi.fn(), answerDecision: vi.fn(), follow: vi.fn() };
});
vi.mock('$lib/ws/events', () => ({ on }));
vi.mock('$lib/ws', () => ({ on }));
vi.mock('$lib/ws/send', async (original) => ({ ...(await original<typeof import('$lib/ws/send')>()), watchThread: follow }));
vi.mock('$lib/stores/viewport', async (original) => ({ ...(await original<typeof import('$lib/stores/viewport')>()), isMobile: (await import('svelte/store')).writable(false) }));
vi.mock('$lib/api/plans', async (original) => ({ ...(await original<typeof import('$lib/api/plans')>()), mutateUserTask: mutate }));
vi.mock('$lib/stores/attentionAnswer.svelte', () => ({ newMutationId: () => 'mutation-1', sendAnswer: answerDecision }));
vi.mock('$lib/product_events', () => ({ emitProductEvent: vi.fn() }));

import ActivityView from './ActivityView.svelte';
import { connectionState } from '$lib/stores/connection';
import { reasoningEffort } from '$lib/stores/threads';
import { keptCommentDrafts } from '$lib/stores/keptCommentDrafts.svelte';

const TASK = 'task:sign-build', DECISION = 'decision:docs-review';
const SOURCE = 'thread-packaging', ASKER = 'thread-conductor';
let host: HTMLElement;
let component: Record<string, unknown> | null = null;
let served: ActivityQueueItem[] = [], notes: ActivityQueueItem[] = [];
/** The threads the server holds, by the item they are on. */
let threads: Record<string, ChatComment[]> = {};
/** What the one-item read returns, by key; anything else is not found. */
let closed: Record<string, unknown> = {};
let posts: Record<string, any>[] = [], reads: Record<string, any>[] = [];
let queueReads = 0, threadReads = 0, viewedPosts = 0;
/** How the next threads reads go: refused with this body, or held open until released. */
let refuse: { status: number; body: unknown } | null = null, hold: Promise<void> | null = null;
let signals: (AbortSignal | undefined)[] = [];
/** How the one-item read is refused, if it is. */
let itemFailure: { status: number; body: unknown } | null = null;

const respond = (status: number, body: unknown) => ({ ok: status < 400, status, json: async () => body }) as Response;
function comment(item: string, quote: string, text: string, over: Partial<ChatComment> = {}): ChatComment {
	const from_off = text.indexOf(quote);
	return {
		id: `comment-${quote}`, cid: 'c1.1', user_message_id: 'input-1', quote, note: 'Which one?', from_off, to_off: from_off + quote.length,
		anchor_prefix: text.slice(Math.max(0, from_off - 32), from_off), anchor_suffix: text.slice(from_off + quote.length).slice(0, 32),
		created_at: '2026-11-24T04:00:00Z', answers: [], delivery_state: 'delivered', ...over,
	} as unknown as ChatComment;
}
const answered = (unread = true) => [{ author_kind: 'agent', assistant_message_id: 'answer-1', user_message_id: 'input-1', cid: 'c1.1', text: 'The second one.', unread, created_at: '2026-11-24T04:30:00Z' }] as unknown as ChatComment['answers'];

async function settle() {
	for (let i = 0; i < 12; i += 1) { await Promise.resolve(); await tick(); }
	flushSync();
}
async function tell(event: string, frame: unknown = {}) { for (const handler of heard.get(event) ?? []) handler(frame); await settle(); }
const pane = () => host.querySelector<HTMLElement>('.pane-col')!;
const body = () => pane().querySelector<HTMLElement>('[data-comment-body]')!;
const row = (key: string) => host.querySelector<HTMLElement>(`#activity-row-${key.replace(/[^A-Za-z0-9_-]/g, '_')}`);
const buttonNamed = (name: string) => [...host.querySelectorAll<HTMLButtonElement>('button')].find((b) => b.textContent?.trim() === name || b.getAttribute('aria-label') === name);
const commentButton = () => host.querySelector<HTMLButtonElement>('.sel-comment');
const box = () => document.querySelector<HTMLTextAreaElement>('[role="dialog"] textarea');
const highlight = () => pane().querySelector<HTMLElement>('[data-comment-ids]');
const change = (key: string, over: (item: ActivityQueueItem) => ActivityQueueItem) => { served = served.map((item) => (item.key === key ? over(item) : item)); };
const describeTask = (description: string) => change(TASK, (item) => ({ ...item, detail: { ...(item.detail as ActivityTaskDetail), description } }));

async function open(key: string) {
	component = mount(ActivityView, { target: host, props: { projectId: 'project-1', onSelectThread: vi.fn() } });
	await settle();
	if (key.startsWith('replies:')) { buttonNamed('Notifications, 1')?.click(); await settle(); }
	row(key)!.querySelector<HTMLButtonElement>('[data-activity-row]')!.click();
	await settle();
}
async function select(words: string) {
	const range = document.createRange(), at = body().textContent!.indexOf(words);
	const walker = document.createTreeWalker(body(), NodeFilter.SHOW_TEXT);
	for (let node = walker.nextNode() as Text | null, seen = 0; node; seen += node.length, node = walker.nextNode() as Text | null) {
		if (at >= seen && at < seen + node.length) range.setStart(node, at - seen);
		if (at + words.length > seen && at + words.length <= seen + node.length) { range.setEnd(node, at + words.length - seen); break; }
	}
	document.getSelection()!.removeAllRanges(); document.getSelection()!.addRange(range);
	document.dispatchEvent(new Event('selectionchange')); flushSync();
}
async function write(words: string, text: string) {
	await select(words);
	commentButton()!.click(); await settle();
	const field = box()!;
	field.value = text; field.dispatchEvent(new Event('input', { bubbles: true })); await settle();
}
async function submit() { document.querySelector<HTMLButtonElement>('[role="dialog"] button.submit')!.click(); await settle(); }

beforeEach(() => {
	host = document.createElement('div'); document.body.append(host);
	served = activityFrameItems(); notes = []; threads = {}; closed = {}; posts = []; reads = [];
	queueReads = 0; threadReads = 0; viewedPosts = 0; refuse = null; hold = null; signals = []; itemFailure = null;
	heard.clear(); mutate.mockReset(); answerDecision.mockReset(); follow.mockReset(); follow.mockReturnValue(() => {});
	connectionState.set('connected');
	vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => { callback(0); return 1; });
	vi.stubGlobal('cancelAnimationFrame', () => {});
	vi.stubGlobal('CSS', { escape: (value: string) => value });
	Object.defineProperty(Range.prototype, 'getClientRects', { value: () => [{ top: 120, bottom: 140, left: 10, right: 60 }], configurable: true });
	Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { value: () => {}, configurable: true });
	vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
		const url = String(input), sent = init?.body ? JSON.parse(String(init.body)) : {};
		if (url.includes('/api/attention/queue')) { queueReads += 1; return respond(200, activityQueueBody(served, notes)); }
		if (url.includes('/chat-comment-threads')) {
			threadReads += 1; signals.push(init?.signal ?? undefined);
			if (hold) await hold;
			if (refuse) return respond(refuse.status, refuse.body);
			return respond(200, { messages: sent.message_ids.map((id: string) => ({ id, thread_id: url.split('/')[3], chat_comments: threads[id] ?? [] })), chat_reply_items: [] });
		}
		if (url.endsWith('/chat-comments')) {
			posts.push({ url, ...sent });
			const { item, note, id } = sent.comment;
			threads[item] = [...(threads[item] ?? []), { ...sent.comment, id, cid: `c${posts.length}.1`, user_message_id: `input-${posts.length}`, note, answers: [], created_at: '2026-11-24T04:00:00Z', delivery_state: 'delivered' }];
			return respond(200, { messages: [{ id: item, thread_id: url.split('/')[3], chat_comments: threads[item] }] });
		}
		if (url.endsWith('/viewed')) { viewedPosts += 1; return respond(200, {}); }
		if (url.includes('/notifications/read')) { reads.push(sent); notes = []; return respond(200, { read: 1 }); }
		const key = /\/api\/attention\/items\/(.+)$/.exec(url)?.[1];
		if (key && itemFailure) return respond(itemFailure.status, itemFailure.body);
		if (key && closed[decodeURIComponent(key)]) return respond(200, closed[decodeURIComponent(key)]);
		return respond(404, {});
	}));
});
afterEach(() => {
	if (component) unmount(component);
	component = null; host.remove();
	keptCommentDrafts.reset();
	document.getSelection()?.removeAllRanges();
	vi.unstubAllGlobals();
});

describe('commenting on an open task or decision', () => {
	it.each([[TASK, SOURCE, 'the code Apple sends'], [DECISION, ASKER, 'without their review']])('%s: the selected words get the Comment button, and the comment goes to its agent at once', async (key, thread, words) => {
		reasoningEffort.set('high');
		await open(key);
		await write(words, 'What happens to the card?');
		await submit();
		expect(posts).toHaveLength(1);
		expect(posts[0].url).toContain(`/api/threads/${thread}/chat-comments`);
		expect(posts[0].comment).toMatchObject({ item: key, quote: words, note: 'What happens to the card?' });
		expect(posts[0].comment).not.toHaveProperty('seq');
		// The open chat's composer is not this item's: its agent runs at its own effort.
		expect(posts[0]).not.toHaveProperty('reasoning_effort');
		expect(posts[0]).not.toHaveProperty('viewing_document');
		expect(highlight()?.textContent).toBe(words);
		// Nothing was answered, chosen or closed.
		expect(mutate).not.toHaveBeenCalled();
		expect(answerDecision).not.toHaveBeenCalled();
		expect(pane().querySelectorAll('input:checked')).toHaveLength(0);
	});

	it('the body is what the person sees, with no words they can’t', async () => {
		await open(DECISION);
		expect(body().textContent).not.toMatch(/Choose (one|any)/);
		expect(pane().querySelector('fieldset')?.getAttribute('aria-label')).toBe('Choose one');
	});

	it('an item that names no agent’s chat has no Comment button', async () => {
		change(TASK, (item) => ({ ...item, source: { ...item.source, thread_id: null as unknown as string } }));
		await open(TASK);
		expect(pane().querySelector('[data-comment-body]')).toBeNull();
		expect(threadReads).toBe(0);
	});

	it('follows its agent’s chat for as long as it is open', async () => {
		const release = vi.fn(); follow.mockReturnValue(release);
		await open(TASK);
		expect(follow).toHaveBeenCalledWith(SOURCE);
		row(DECISION)!.querySelector<HTMLButtonElement>('[data-activity-row]')!.click(); await settle();
		expect(release).toHaveBeenCalledTimes(1);
	});
});

describe('hearing about an answer', () => {
	const text = () => body().textContent!;
	async function openWithComment() {
		await open(TASK);
		threads[TASK] = [comment(TASK, 'Apple ID', text())];
		await tell('chat_comments_changed', { thread_id: SOURCE, target_seqs: [], target_items: [TASK] });
		expect(highlight()?.textContent).toBe('Apple ID');
	}

	const landed = { thread_id: SOURCE, target_seqs: [], target_items: [TASK] };
	const queuedComment = (over: Partial<ChatComment> = {}) => { threads[TASK] = [comment(TASK, 'Apple ID', text(), { delivery_state: 'queued', ...over })]; };

	it('a notice naming the item shows it on the words and on the row', async () => {
		await openWithComment();
		threads[TASK] = [{ ...threads[TASK][0], answers: answered() }];
		change(TASK, (item) => ({ ...item, detail: { ...item.detail, unread_replies: 1 } as ActivityQueueItem['detail'] }));
		await tell('chat_comments_changed', landed);
		expect(highlight()?.hasAttribute('data-unread')).toBe(true);
		expect(row(TASK)?.textContent).toContain('1 unread reply');
	});

	it('its agent’s updates and finished turns read nothing again while no comment here is queued', async () => {
		await openWithComment();
		const before = [queueReads, threadReads];
		await tell('thread_updates_changed', { thread_ids: [SOURCE] });
		await tell('turn_complete', { thread_id: SOURCE });
		expect([queueReads, threadReads]).toEqual(before);
	});

	it('an answer on another item of the same agent leaves this one’s threads alone', async () => {
		await openWithComment();
		const before = threadReads;
		await tell('chat_comments_changed', { ...landed, target_items: ['task:another'] });
		expect(threadReads).toBe(before);
	});

	it('an answer on an item that has closed brings its row at once', async () => {
		await open(TASK);
		const key = 'replies:task:closed-one';
		notes = [activityItem({
			key, kind: 'replies', title: 'Book the hall', source: activitySource('Packaging & Onboarding', SOURCE), external_id: key,
			detail: { item: 'task:closed-one', unread: 1, latest_answer_id: 'answer-9', agents: ['Packaging & Onboarding'] },
		})];
		await tell('chat_comments_changed', { ...landed, target_items: ['task:closed-one'] });
		expect(buttonNamed('Notifications, 1')).toBeDefined();
	});

	it.each(['comment', 'reply'])('a queued %s held when its agent’s turn ends says when it sends', async (what) => {
		await open(TASK);
		const held = { delivery_state: 'queued', delivery_error: null, delivering_reason: null } as const;
		const reply = [{ author_kind: 'user', user_message_id: 'input-2', cid: 'c2.1', text: 'And the code?', unread: false, created_at: '2026-11-24T04:40:00Z', ...held }] as unknown as ChatComment['answers'];
		if (what === 'comment') queuedComment(); else queuedComment({ delivery_state: 'delivered', answers: reply });
		await tell('chat_comments_changed', landed);
		const before = threadReads;
		await tell('turn_complete', { thread_id: 'thread-elsewhere' });
		expect(threadReads).toBe(before);
		// The hold: still queued, with the server's proof that nothing was sent and what it waits on.
		const hold_ = { delivery_error: 'account_signed_out', write_outcome: 'proved_no_write' } as const;
		if (what === 'comment') queuedComment(hold_);
		else threads[TASK] = [{ ...threads[TASK][0], answers: [{ ...reply[0], ...hold_ }] as unknown as ChatComment['answers'] }];
		await tell('turn_complete', { thread_id: SOURCE });
		expect(threadReads).toBe(before + 1);
		highlight()!.click(); await settle();
		expect(document.querySelector('[role="dialog"]')?.innerHTML).toContain(`This ${what} sends when the account is available.`);
	});

	it('changes during a read become one more read after it, a queued comment’s turn end among them', async () => {
		await open(TASK);
		queuedComment();
		await tell('chat_comments_changed', landed);
		let release = () => {};
		hold = new Promise<void>((resolve) => { release = resolve; });
		const before = threadReads;
		await tell('chat_comments_changed', landed);
		await tell('turn_complete', { thread_id: SOURCE });
		await tell('chat_comments_changed', landed);
		expect(threadReads).toBe(before + 1);
		hold = null; release(); await settle();
		expect(threadReads).toBe(before + 2);
	});

	it('leaving the item cancels the read still open', async () => {
		await open(TASK);
		hold = new Promise<void>(() => {});
		await tell('chat_comments_changed', landed);
		const open_ = signals.at(-1);
		expect(open_?.aborted).toBe(false);
		row(DECISION)!.querySelector<HTMLButtonElement>('[data-activity-row]')!.click(); await settle();
		expect(open_?.aborted).toBe(true);
	});

	it('tells screen readers of a new answer in chat’s words, once, and not what was there when it opened', async () => {
		const said = () => [...pane().querySelectorAll('.reply-announcements > div')].map((node) => node.textContent);
		await openWithComment();
		threads[TASK] = [{ ...threads[TASK][0], answers: answered() }];
		await tell('chat_comments_changed', landed);
		expect(said()).toEqual(['New reply on “Apple ID”']);
		await tell('chat_comments_changed', landed);
		expect(said()).toEqual(['New reply on “Apple ID”']);
		row(DECISION)!.querySelector<HTMLButtonElement>('[data-activity-row]')!.click(); await settle();
		row(TASK)!.querySelector<HTMLButtonElement>('[data-activity-row]')!.click(); await settle();
		expect(highlight()?.hasAttribute('data-unread')).toBe(true);
		expect(said()).toEqual([]);
	});

	it('opening the answer marks it read and reads the list again', async () => {
		await openWithComment();
		threads[TASK] = [{ ...threads[TASK][0], answers: answered() }];
		await tell('chat_comments_changed', landed);
		const before = queueReads;
		highlight()!.click(); await settle(); await settle();
		expect(viewedPosts).toBe(1);
		expect(queueReads).toBeGreaterThan(before);
		expect(document.querySelector('[role="dialog"]')?.textContent).toContain('The second one.');
	});

	it('a thread closing on the item gives focus back to its words, a caret left in the chat or not', async () => {
		await openWithComment();
		const chat = document.createElement('div');
		chat.innerHTML = '<div class="messages"><div class="message assistant" data-message-id="m1">The bank answers today.</div></div>';
		document.body.append(chat);
		highlight()!.click(); await settle();
		document.getSelection()!.collapse(chat.querySelector('.message')!.firstChild, 3);
		document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
		await vi.waitFor(() => expect(document.activeElement).toBe(highlight()));
		chat.remove();
	});

	it('a thread closing on the item leaves words selected in the chat beside it alone', async () => {
		await openWithComment();
		const chat = document.createElement('div');
		chat.innerHTML = '<div class="messages"><div class="message assistant" data-message-id="m1">The bank answers today.</div></div>';
		document.body.append(chat);
		highlight()!.click(); await settle();
		expect(document.querySelector('[role="dialog"]')).not.toBeNull();
		document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
		// The popover has begun to close and is still leaving.
		expect(document.querySelector('[role="dialog"]')).not.toBeNull();
		document.getSelection()!.selectAllChildren(chat.querySelector('.message')!);
		await vi.waitFor(() => expect(document.querySelector('[role="dialog"]')).toBeNull());
		await settle();
		expect(document.getSelection()!.toString()).toBe('The bank answers today.');
		chat.remove();
	});
});

describe('threads that can’t be read', () => {
	const line = () => [...pane().querySelectorAll('[role="status"]')].find((node) => node.textContent?.includes('load comments'));
	const LINE = 'Couldn’t load comments. Check the connection and retry.';
	beforeEach(() => { vi.spyOn(console, 'error').mockImplementation(() => {}); });

	it('says so under the text with the server’s reference, until Retry succeeds', async () => {
		refuse = { status: 500, body: { detail: 'secret detail', reference: 'K7M2QX' } };
		await open(TASK);
		expect(line()?.textContent).toContain(LINE);
		expect(line()?.textContent).toContain('Reference: K7M2QX');
		expect(pane().textContent).not.toContain('secret detail');
		expect(body().compareDocumentPosition(line()!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
		// It is not among the words that can be commented on.
		expect(body().contains(line()!)).toBe(false);
		refuse = null; threads[TASK] = [comment(TASK, 'Apple ID', body().textContent!)];
		buttonNamed('Retry')!.click(); await settle();
		expect(line()).toBeUndefined();
		expect(highlight()?.textContent).toBe('Apple ID');
	});

	it('a failed re-read keeps the threads on screen and still says so', async () => {
		await open(TASK);
		threads[TASK] = [comment(TASK, 'Apple ID', body().textContent!)];
		await tell('chat_comments_changed', { thread_id: SOURCE, target_items: [TASK] });
		refuse = { status: 503, body: null };
		await tell('connected');
		expect(line()?.textContent).toContain(LINE);
		expect(line()?.textContent).not.toContain('Reference');
		expect(highlight()?.textContent).toBe('Apple ID');
		refuse = null; await tell('connected');
		expect(line()).toBeUndefined();
	});
});

describe('an item that is reworded', () => {
	const BEFORE = 'When the build asks for it, please sign in with your own Apple ID before noon today and enter the code.';
	async function commented(quote: string, before = BEFORE) {
		describeTask(before);
		await open(TASK);
		threads[TASK] = [comment(TASK, quote, body().textContent!)];
		await tell('chat_comments_changed', { thread_id: SOURCE, target_items: [TASK] });
		expect(highlight()?.textContent).toBe(quote);
	}
	const reword = async (description: string) => { describeTask(description); await tell('plans_changed'); await settle(); };
	const words = () => pane().querySelector('.body')?.textContent;

	it('shows exactly the new words, with the highlight on its own', async () => {
		await commented('Apple ID');
		const after = `Two steps are left. ${BEFORE}`;
		await reword(after);
		expect(words()).toBe(after);
		expect(highlight()?.textContent).toBe('Apple ID');
	});

	it('puts the thread under the text when its words are gone, saying why, and no words are mixed', async () => {
		await commented('Apple ID');
		const after = 'Nothing to sign in to any more: read the code out to the agent instead.';
		await reword(after);
		expect(words()).toBe(after);
		expect(highlight()).toBeNull();
		expect(pane().querySelector('[data-comment-uuid="comment-Apple ID"]')).not.toBeNull();
		expect(pane().textContent).toContain('This text can’t be highlighted in the task.');
	});

	it('does not move to the same words elsewhere once its own are cut', async () => {
		await commented('Pay it.', 'Pay it. The other bank asked for the very same thing in its letter: Pay it.');
		await reword('The other bank asked for the very same thing in its letter: Pay it.');
		expect(highlight()).toBeNull();
		expect(pane().querySelector('[data-comment-uuid]')).not.toBeNull();
	});
});

describe('an unsent comment when the item closes', () => {
	const gone = (key: string) => { served = served.filter((item) => item.key !== key); };
	const openKey = () => host.querySelector('[data-activity-row][aria-current="true"]')?.closest('li')?.id;

	it('the item leaving by itself keeps the pane, and the comment can still be sent', async () => {
		await open(TASK);
		await write('Apple ID', 'Whose?');
		gone(TASK); await tell('plans_changed');
		expect(box()?.value).toBe('Whose?');
		await submit();
		expect(posts[0].comment).toMatchObject({ item: TASK, note: 'Whose?' });
	});

	it.each([['Done', 'half written', true], ['Won’t do', 'half written', true], ['Done', '', false], ['Won’t do', '', false]])('pressing %s with “%s” in a comment: the pane stays: %s', async (name, text, stays) => {
		await open(TASK);
		if (text) await write('Apple ID', text);
		mutate.mockImplementation(async () => { gone(TASK); return { status: 'success' }; });
		buttonNamed(name)!.click(); await settle(); await settle();
		expect(mutate).toHaveBeenCalledTimes(1);
		if (!stays) { expect(openKey()).not.toBe(row(TASK)?.id ?? 'left'); expect(body()?.textContent ?? '').not.toContain('Apple ID'); return; }
		expect(box()?.value).toBe(text);
		expect(body().textContent).toContain('Apple ID');
		const over = () => {
			for (const close of ['Done', 'Won’t do']) expect(buttonNamed(close)).toBeUndefined();
			expect(pane().querySelector('[data-ask-card]')).toBeNull();
			expect(pane().textContent).toContain('No longer waiting on you.');
		};
		over();
		await submit();
		expect(posts[0].comment).toMatchObject({ item: TASK, note: text });
		over();
	});

	it.each([[true], [false]])('answering the decision with a comment half written (%s) keeps it, else moves on', async (half) => {
		await open(DECISION);
		if (half) await write('without their review', 'And if one objects?');
		pane().querySelector<HTMLInputElement>('input[value="ship"]')!.click(); await settle();
		answerDecision.mockImplementation(async () => { gone(DECISION); return { status: 'ok' }; });
		buttonNamed('Answer')!.click(); await settle(); await settle();
		expect(answerDecision).toHaveBeenCalledTimes(1);
		if (!half) { expect(pane().textContent).not.toContain('without their review'); return; }
		expect(box()?.value).toBe('And if one objects?');
		const chosen = pane().querySelector('input[value="ship"]')!.closest('label')!.querySelector('b')!.textContent;
		const receipt = () => {
			expect(pane().querySelector('[data-ask-card]')?.getAttribute('aria-label')).toBe('Decision answered');
			expect(pane().querySelector('[data-ask-card]')?.textContent).toContain(`Answered: ${chosen}.`);
			expect(pane().textContent).not.toContain('Waiting for your answer');
			expect(buttonNamed('Answer')).toBeUndefined();
		};
		receipt();
		await submit();
		expect(posts[0].comment).toMatchObject({ item: DECISION, note: 'And if one objects?' });
		receipt();
	});

	it('a pick-any decision’s receipt names everything picked', async () => {
		change(DECISION, (item) => ({ ...item, detail: { ...item.detail, pick: 'any', recommendation: [] } as ActivityQueueItem['detail'] }));
		await open(DECISION);
		await write('without their review', 'And if one objects?');
		const picks = [...pane().querySelectorAll<HTMLInputElement>('input[type="checkbox"]')];
		for (const pick of picks) { pick.click(); await settle(); }
		answerDecision.mockImplementation(async () => { gone(DECISION); return { status: 'ok' }; });
		buttonNamed('Answer')!.click(); await settle(); await settle();
		const labels = picks.map((pick) => pick.closest('label')!.querySelector('b')!.textContent);
		expect(labels.length).toBeGreaterThan(1);
		expect(pane().querySelector('[data-ask-card]')?.textContent).toContain(`Answered: ${labels.join(', ')}.`);
	});
});

describe('a closed item with an unread answer', () => {
	const key = `replies:${TASK}`, quote = 'Apple ID', words = 'Sign in with your Apple ID.';
	const source = activitySource('Packaging & Onboarding', SOURCE);
	beforeEach(() => {
		notes = [activityItem({
			key, kind: 'replies', title: 'Sign the build', source, external_id: key,
			detail: { item: TASK, unread: 1, latest_answer_id: 'answer-1', agents: ['Packaging & Onboarding'] },
		})];
		closed[TASK] = activityItem({ key: TASK, kind: 'task', title: 'Sign the build', source, detail: { plan_id: 'p', node_id: 'n', description: words } as never });
		threads[TASK] = [comment(TASK, quote, `Sign the build ${words}`, { answers: answered() })];
	});

	it('opens in the same pane with its thread, and nothing to act on it with', async () => {
		await open(key);
		expect(row(key)?.textContent).toContain('1 unread reply');
		expect(body().textContent!.replace(/\s+/g, ' ').trim()).toBe(`Sign the build ${words}`);
		expect(highlight()?.textContent).toBe(quote);
		expect(highlight()?.hasAttribute('data-unread')).toBe(true);
		expect(buttonNamed('Done')).toBeUndefined();
		expect(buttonNamed('Won’t do')).toBeUndefined();
	});

	it('a closed decision shows its options, none of which can be chosen, and what was chosen', async () => {
		const decision = served.find((item) => item.key === DECISION)!;
		notes = [{ ...notes[0], detail: { ...notes[0].detail, item: DECISION } as ActivityQueueItem['detail'] }];
		closed[DECISION] = { ...decision, detail: { ...(decision.detail as DecisionDetail), revision: undefined, answer: { option_id: 'wake', text: null } } };
		await open(key);
		const inputs = [...pane().querySelectorAll<HTMLInputElement>('input[type="radio"]')];
		expect(inputs.length).toBe(2);
		expect(inputs.every((input) => input.disabled)).toBe(true);
		expect(inputs.find((input) => input.checked)?.value).toBe('wake');
		expect(buttonNamed('Answer')).toBeUndefined();
	});

	it('its × marks it read up to the answer it showed, and Mark all read takes it with the documents', async () => {
		const read = { item: TASK, thread_id: SOURCE, through_answer_id: 'answer-1' };
		await open(key);
		const again = notes;
		buttonNamed('Mark Sign the build read')!.click(); await settle();
		expect(reads).toEqual([{ documents: [], items: [read] }]);
		notes = again; await tell('connected');
		buttonNamed('Mark all read')!.click(); await settle();
		expect(reads[1]).toEqual({ documents: [], items: [read] });
	});

	it('stays open, saying every reply is read, once its answer is', async () => {
		await open(key);
		notes = []; await tell('connected');
		expect(row(key)?.textContent).toContain('All replies read');
		expect(body().textContent).toContain(words);
	});

	it('a failed read shows the server’s reference, and Retry opens it', async () => {
		itemFailure = { status: 500, body: { detail: 'secret detail', reference: 'K7M2QX' } };
		await open(key);
		expect(pane().textContent).toContain('This task couldn’t load. Try again.');
		expect(pane().textContent).toContain('Reference: K7M2QX');
		expect(pane().textContent).not.toContain('secret detail');
		itemFailure = null;
		buttonNamed('Retry')!.click(); await settle();
		expect(body().textContent).toContain(words);
	});

	it('says when its threads can’t be read', async () => {
		vi.spyOn(console, 'error').mockImplementation(() => {});
		refuse = { status: 500, body: { reference: 'K7M2QX' } };
		await open(key);
		expect(pane().textContent).toContain('Couldn’t load comments. Check the connection and retry.');
		expect(pane().textContent).toContain('Reference: K7M2QX');
	});

	it('says so plainly when it is no longer there', async () => {
		closed = {};
		await open(key);
		expect(pane().textContent).toContain('This task is no longer available.');
		expect(pane().querySelector('[role="alert"]')).toBeNull();
	});
});

describe('with room beside the text', () => {
	const words = 'the second code', text = 'Wait for the second code, then type it on your own phone.', card = () => pane().querySelector<HTMLElement>('[data-notice-scroll] > .chat-margin [data-margin-card]');
	let wide = true;
	beforeEach(() => {
		wide = true;
		describeTask(text);
		threads = {};
		// jsdom lays nothing out: the pane's width and the two widths the room rule reads are given.
		const real = window.getComputedStyle.bind(window), sizes: Record<string, string> = { '--transcript-max-width': '600px', '--margin-column': '308px' };
		vi.spyOn(window, 'getComputedStyle').mockImplementation((el, pseudo) => {
			const style = real(el, pseudo), read = style.getPropertyValue.bind(style);
			style.getPropertyValue = (name) => sizes[name] ?? read(name);
			return style;
		});
		const box = HTMLElement.prototype.getBoundingClientRect;
		vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
			return this.matches('[data-notice-scroll]') ? new DOMRect(0, 0, wide ? 1425 : 1145, 800) : box.call(this);
		});
	});
	afterEach(() => { vi.restoreAllMocks(); });
	/** Opens the task, then its thread lands on the words as they are drawn. */
	async function openThread(on = words, drawn?: string) {
		await open(TASK);
		threads = { [TASK]: [comment(TASK, on, drawn ?? body().textContent!, { answers: answered() })] };
		await tell('chat_comments_changed', { thread_id: SOURCE, target_seqs: [], target_items: [TASK] });
	}

	it('a thread is a card in the pane’s own scroller, and its highlight picks it with no popover', async () => {
		await openThread();
		expect(card()?.textContent).toContain('Which one?');
		expect(card()?.querySelector('.chat-margin-card')?.classList.contains('selected')).toBe(false);
		// Outside the words, so a selection never takes a card's text with it.
		expect(body().contains(card())).toBe(false);
		highlight()!.click(); await settle();
		expect(card()?.querySelector('.chat-margin-card')?.classList.contains('selected')).toBe(true);
		expect(document.querySelector('[role="dialog"]')).toBeNull();
		expect(viewedPosts).toBe(1);
	});

	it('Escape and a press on the text let the picked card go, and the item stays open', async () => {
		await openThread();
		const picked = () => card()?.querySelector('.chat-margin-card')?.classList.contains('selected');
		highlight()!.click(); await settle();
		window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', cancelable: true })); await settle();
		expect(picked()).toBe(false);
		highlight()!.click(); await settle();
		expect(picked()).toBe(true);
		pane().querySelector<HTMLElement>('h1')!.click(); await settle();
		expect(picked()).toBe(false);
		expect(body().textContent).toContain(words);
	});

	it('a new comment is written in the column, level with its words', async () => {
		await openThread();
		await select('your own phone');
		commentButton()!.click(); await settle();
		const field = pane().querySelector<HTMLTextAreaElement>('.chat-margin [data-margin-card="composer"] textarea')!;
		expect(field).not.toBeNull();
		field.value = 'And this?'; field.dispatchEvent(new Event('input', { bubbles: true })); await settle();
		pane().querySelector<HTMLButtonElement>('.chat-margin [data-margin-card="composer"] button.submit')!.click(); await settle();
		expect(posts).toHaveLength(1);
		expect(posts[0].comment.item).toBe(TASK);
		expect(pane().querySelectorAll('.chat-margin [data-margin-card]')).toHaveLength(2);
	});

	it('a thread whose words were cut keeps its card, and is not shown twice', async () => {
		await openThread('words that are gone', 'words that are gone');
		expect(card()?.textContent).toContain('Which one?');
		expect(pane().querySelectorAll('.chat-comment-threads')).toHaveLength(1);
	});

	it('without the room there is no column, and the highlight opens its popover', async () => {
		wide = false;
		await openThread();
		expect(pane().querySelector('.chat-margin')).toBeNull();
		highlight()!.click(); await settle();
		expect(document.querySelector('[role="dialog"]')?.textContent).toContain('Which one?');
	});

	it('an item with no threads has no column', async () => {
		await open(TASK);
		expect(pane().querySelector('.chat-margin')).toBeNull();
	});
});
