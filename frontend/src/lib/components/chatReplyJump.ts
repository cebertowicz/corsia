import { tick } from 'svelte';
import { get } from 'svelte/store';
import { activeThreadId, messages } from '$lib/stores/threads';
import { chatReplyJump } from '$lib/stores/chatReplyJump';
import type { AttentionDestination } from '$lib/api/attentionQueue';
import type { PagerState } from '$lib/messagePager';
import type { RunLoad, RunStub } from '$lib/focusRuns';
import { commentLanding } from './chatUnreadTargets';
import { readerPlaced } from './messageListScrollControl';

export type JumpPort = {
	pager: () => PagerState;
	runs: () => readonly RunStub[];
	loads: () => Record<string, RunLoad>;
	loadOlder: () => Promise<void>;
	loadRun: (run: RunStub) => Promise<void>;
	element: () => HTMLElement | undefined;
	generation: () => number;
};

/** A read that can fail and offer Retry: the pager's older page, or a Focus run by its newest row's id. */
type Read = PagerState | string;
type Item = { destination: AttentionDestination; threadId: string; generation: number; version: number; failed?: Read | null };

export function createChatReplyJumper(port: JumpPort) {
	let pending: Item | null = null;
	let version = 0;
	let running = false;
	const current = (item: Item) =>
		item.version === version && item.threadId === get(activeThreadId) && item.generation === port.generation();
	const loadedFor = (item: Item) => get(messages).some(row => row.thread_id === item.threadId && row.id === item.destination.id);
	const stubFor = (item: Item) => port.runs().find(run => run.firstSeq <= item.destination.seq! && item.destination.seq! <= run.lastSeq);
	const neededRun = (item: Item) => loadedFor(item) ? undefined : stubFor(item);
	const hasFailed = (read: Read) => typeof read === 'string' ? !!port.loads()[read]?.error : read.error;
	/** The failed read the jump is held on, if any. */
	const failedRead = (item: Item): Read | null =>
		[port.pager(), neededRun(item)?.lastId].find(read => read !== undefined && hasFailed(read)) ?? null;
	/** A page or Focus run read the jump needs is in flight or failed; its settling resumes the jump. */
	const waiting = (item: Item) => {
		item.failed = failedRead(item);
		const run = neededRun(item);
		return !!item.failed || port.pager().loading || !!(run && port.loads()[run.lastId]?.loading);
	};
	/**
	 * Only the person's Retry continues a jump whose read failed. Retry clears the failure on the read itself; a re-read
	 * of the newest page puts another read in its place and leaves it failed. The person may be reading again by then.
	 */
	const abandoned = (item: Item) => !!item.failed && hasFailed(item.failed) && failedRead(item) !== item.failed;

	async function run(item: Item): Promise<boolean> {
		const { destination, threadId } = item;
		const target = { threadId, messageId: destination.id, seq: destination.seq!, cid: destination.cid! };
		const loaded = () => loadedFor(item);
		const stub = () => stubFor(item);
		while (!loaded() && !stub() && port.pager().hasMore && !port.pager().error && !port.pager().loading && current(item)) {
			const pager = port.pager(), before = pager.oldestId;
			await port.loadOlder();
			// A re-read of the newest page swaps the pager and drops this read: ask again. The same pager, not moved, has no more to give.
			if (port.pager() === pager && pager.oldestId === before) break;
		}
		if (!current(item)) return false;
		if (waiting(item)) return true;
		// A re-read can move the run's newest end, and its reads are recorded under that end: look the run up each time.
		for (let run = stub(); !loaded() && run && current(item); run = stub()) {
			if (waiting(item)) return true;
			const before = port.loads()[run.lastId];
			if (before?.hasMore === false) break;
			await port.loadRun(run);
			if (port.loads()[run.lastId] === before) break; // the read did not run
		}
		if (!loaded() || !current(item)) return false;
		chatReplyJump.set(target);
		await tick();
		await new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));
		if (!current(item)) {
			if (get(chatReplyJump) === target) chatReplyJump.set(null);
			return false;
		}
		const element = port.element();
		const comment = get(messages).find(message => message.id === target.messageId && message.thread_id === threadId)
			?.chat_comments?.find(comment => comment.cid === target.cid && (!destination.user_message_id || comment.user_message_id === destination.user_message_id));
		// The highlight when the comment's text is still in the message; otherwise the detached thread rendered under it.
		const landing = element && comment ? commentLanding(element, target.messageId, comment) : null;
		const mark = landing?.hasAttribute('data-comment-ids') ? landing : null;
		chatReplyJump.set(null);
		if (!landing) return false;
		landing.scrollIntoView({ block: 'center' });
		if (element) readerPlaced(element);
		landing.focus({ preventScroll: true });
		const landedClass = mark ? 'chat-reply-mark-landed' : 'chat-reply-landed';
		landing.classList.add(landedClass);
		mark?.click();
		const clear = () => landing.classList.remove(landedClass);
		if (matchMedia('(prefers-reduced-motion: reduce)').matches) {
			element?.addEventListener('scroll', clear, { once: true });
			landing.addEventListener('pointerdown', clear, { once: true });
		} else window.setTimeout(clear, 2000);
		return false;
	}

	function resume(): void {
		if (!pending || running) return;
		if (!current(pending) || abandoned(pending)) { pending = null; return; }
		if (waiting(pending)) return;
		const item = pending;
		running = true;
		void run(item).then((deferred) => {
			if (pending === item && !deferred) pending = null;
		}).finally(() => {
			running = false;
			resume();
		});
	}

	return {
		jump(destination: AttentionDestination) {
			const threadId = get(activeThreadId);
			if (!threadId || !destination.cid || typeof destination.seq !== 'number') return;
			pending = { destination, threadId, generation: port.generation(), version: ++version };
			resume();
		},
		resume,
		cancel() { ++version; pending = null; },
	};
}
