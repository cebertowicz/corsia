import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { flushSync, mount, tick, unmount } from 'svelte';
import { activeThreadId, activeToolsByThread, messages } from '$lib/stores/threads';
import { openAtDivider, threadUpdateCards, visitDividers } from '$lib/stores/threadUpdateCards';
import { _resetTurnStateForTests, applyLifecycle } from '$lib/ws/turnState';
import { _resetCheckpointsForTests } from '$lib/stores/checkpoints';
import MessageList from './MessageList.svelte';
import { readerPlaced } from './messageListScrollControl';
import { keepInView } from '$lib/actions/keepInView';

// #1973: rows that change height in place, after the follow of the send that brought them has let go.
const THREAD_ID = 'settling-rows-thread';
const VIEWPORT = 500;
let content = 5000;
let host: HTMLElement;
let component: Record<string, unknown> | null = null;
const frames = new Map<number, FrameRequestCallback>();
let lastFrame = 0;
let realRaf: typeof requestAnimationFrame;
let realCancel: typeof cancelAnimationFrame;

const row = (id: string, extra: Record<string, unknown> = {}) => ({
	id, thread_id: THREAD_ID, role: 'user', content: 'hello', created_at: '2026-08-01T00:00:00Z', ...extra,
});
const show = (...rows: unknown[]) => { messages.set(rows as never); flushSync(); };

/** Mounts the list at its newest message and returns the scroller with every later place written to it. */
function renderAtNewest(): { element: HTMLElement; writes: number[] } {
	component = mount(MessageList, {
		target: host,
		props: { messagesEl: undefined, userIsNearBottom: true, ignoreScrollEvents: false, onOpenLightbox: () => {} },
	});
	flushSync();
	const element = host.querySelector<HTMLElement>('.messages')!;
	let value = content - VIEWPORT;
	const writes: number[] = [];
	Object.defineProperty(element, 'scrollHeight', { configurable: true, get: () => content });
	Object.defineProperty(element, 'clientHeight', { configurable: true, get: () => VIEWPORT });
	Object.defineProperty(element, 'scrollTop', {
		configurable: true, get: () => value, set: (next: number) => { value = Math.min(next, content - VIEWPORT); writes.push(value); },
	});
	return { element, writes };
}

async function settle(): Promise<void> {
	flushSync();
	await tick();
	flushSync();
	for (let i = 0; i < 5; i++) {
		// As in a browser, a callback can cancel a later one in the same frame.
		for (const id of [...frames.keys()]) {
			const frame = frames.get(id);
			frames.delete(id);
			frame?.(0);
		}
		flushSync();
	}
}

beforeEach(() => {
	realRaf = globalThis.requestAnimationFrame;
	realCancel = globalThis.cancelAnimationFrame;
	frames.clear();
	globalThis.requestAnimationFrame = (callback) => { frames.set(++lastFrame, callback); return lastFrame; };
	globalThis.cancelAnimationFrame = (id) => { frames.delete(id); };
	content = 5000;
	host = document.createElement('div');
	document.body.appendChild(host);
	activeThreadId.set(THREAD_ID);
	activeToolsByThread.set(new Map());
	openAtDivider.set(null);
	threadUpdateCards.set({});
	visitDividers.set({});
	_resetTurnStateForTests();
});

afterEach(() => {
	if (component) unmount(component);
	component = null;
	host.remove();
	globalThis.requestAnimationFrame = realRaf;
	globalThis.cancelAnimationFrame = realCancel;
	activeThreadId.set(null);
	messages.set([]);
	_resetTurnStateForTests();
	_resetCheckpointsForTests();
});

describe('a chat at its newest message follows rows that grow in place', () => {
	it('follows the time that appears under a sent message once it is delivered', async () => {
		show(row('a', { _optimistic: true }));
		const { element } = renderAtNewest();
		await settle();
		content += 17;
		show(row('a', { delivery_state: 'delivered' }));
		await settle();
		expect(element.scrollTop).toBe(content - VIEWPORT);
	});

	it('follows an earlier message that is delivered while a later one still waits', async () => {
		show(row('a', { delivery_state: 'queued' }), row('b', { delivery_state: 'queued' }));
		const { element } = renderAtNewest();
		await settle();
		content += 17;
		show(row('a', { delivery_state: 'delivered' }), row('b', { delivery_state: 'queued' }));
		await settle();
		expect(element.scrollTop).toBe(content - VIEWPORT);
	});

	it('follows the waiting dots when the turn starts', async () => {
		show(row('a', { delivery_state: 'delivered' }));
		const { element } = renderAtNewest();
		await settle();
		content += 44;
		applyLifecycle(THREAD_ID, { turnId: 'turn-1', turnOrder: 1 });
		await settle();
		expect(element.scrollTop).toBe(content - VIEWPORT);
	});

	it('leaves a reader above the newest message where they are', async () => {
		show(row('a', { _optimistic: true }));
		const { element, writes } = renderAtNewest();
		await settle();
		element.dispatchEvent(new Event('wheel'));
		element.scrollTop = 1000;
		element.dispatchEvent(new Event('scroll'));
		flushSync();
		writes.length = 0;
		content += 61;
		show(row('a', { delivery_state: 'delivered' }));
		applyLifecycle(THREAD_ID, { turnId: 'turn-1', turnOrder: 1 });
		await settle();
		expect(writes).toEqual([]);
	});

	it('leaves a reader where a script has just put them, though a line lands in the same frame', async () => {
		show(row('a', { delivery_state: 'delivered' }));
		const { element } = renderAtNewest();
		await settle();
		(component as { followBottom: () => void }).followBottom();
		content += 24;
		element.scrollTop = 300;
		readerPlaced(element);
		await settle();
		expect(element.scrollTop).toBe(300);
	});

	it('leaves a reply field brought back by typing in view, though a line lands in the same frame', async () => {
		show(row('a', { delivery_state: 'delivered' }));
		const { element } = renderAtNewest();
		element.style.overflowY = 'auto';
		const field = document.createElement('textarea');
		field.scrollIntoView = () => { element.scrollTop = 300; };
		element.append(field);
		const action = keepInView(field, { enabled: true });
		await settle();
		(component as { scrollToBottom: () => void }).scrollToBottom();
		await settle();
		field.dispatchEvent(new Event('input'));
		(component as { followBottom: () => void }).followBottom();
		content += 24;
		await settle();
		expect(element.scrollTop).toBe(300);
		action.destroy();
	});

	it('writes nothing when older messages load or the same messages are read again', async () => {
		show(row('b', { delivery_state: 'delivered' }));
		const { writes } = renderAtNewest();
		await settle();
		writes.length = 0;
		show(row('a', { delivery_state: 'delivered' }), row('b', { delivery_state: 'delivered' }));
		await settle();
		expect(writes).toEqual([]);
	});
});
