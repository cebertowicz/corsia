import { tick } from 'svelte';
import { get } from 'svelte/store';
import { activeThreadId, messages } from '$lib/stores/threads';
import { chatReplyJump } from '$lib/stores/chatReplyJump';
import type { AttentionDestination } from '$lib/api/attentionQueue';
import type { PagerState } from '$lib/messagePager';
import type { RunLoad, RunStub } from '$lib/focusRuns';
import { commentLanding } from './chatUnreadTargets';

export type JumpPort = {
	pager: () => PagerState;
	runs: () => readonly RunStub[];
	loads: () => Record<string, RunLoad>;
	loadOlder: () => Promise<void>;
	loadRun: (run: RunStub) => Promise<void>;
	element: () => HTMLElement | undefined;
	generation: () => number;
	/** The reader chose where to be: stops this visit's own landings (last read, live edge) and any re-pin already on its way. */
	holdLandings?: () => void;
	/** The message asked for is not in the chat, so nothing was gone to. */
	missed?: () => void;
};

type Target = Pick<AttentionDestination, 'id' | 'seq' | 'cid' | 'user_message_id'>;
/** `whole`: the message itself is the target, not a comment on it. */
type Item = { destination: Target; threadId: string; generation: number; version: number; whole?: boolean };

/** Goes to a message and marks it until the reader's next press or key, as a document keeps the comment it landed on marked. */
function landOnMessage(row: HTMLElement) {
	row.scrollIntoView({ block: 'center' });
	row.tabIndex = -1;
	row.focus({ preventScroll: true });
	row.classList.remove('chat-message-left');
	row.classList.add('chat-message-landed');
	const clear = () => {
		// The mark fades, then its class goes.
		row.addEventListener('animationend', () => row.classList.remove('chat-message-left'), { once: true });
		row.classList.replace('chat-message-landed', 'chat-message-left');
		for (const input of ['pointerdown', 'keydown']) window.removeEventListener(input, clear, true);
	};
	for (const input of ['pointerdown', 'keydown']) window.addEventListener(input, clear, true);
}

export function createChatReplyJumper(port: JumpPort) {
	let pending: Item | null = null;
	let version = 0;
	let running = false;
	const current = (item: Item) =>
		item.version === version && item.threadId === get(activeThreadId)
		// A chat just opened can read its first page again; its message is still the one asked for.
		&& (item.whole || item.generation === port.generation());
	const loadedFor = (item: Item) => get(messages).some(row => row.thread_id === item.threadId && row.id === item.destination.id);
	const stubFor = (item: Item) => port.runs().find(run => run.firstSeq <= item.destination.seq! && item.destination.seq! <= run.lastSeq);
	/** A page or Focus run read the jump needs is in flight or failed; its settling resumes the jump. */
	const waiting = (item: Item) => {
		if (port.pager().loading || port.pager().error) return true;
		const run = loadedFor(item) ? undefined : stubFor(item);
		const state = run && port.loads()[run.lastId];
		return !!(state?.loading || state?.error);
	};

	async function run(item: Item): Promise<boolean> {
		const { destination, threadId } = item;
		const target = { threadId, messageId: destination.id, seq: destination.seq!, cid: destination.cid };
		const loaded = () => loadedFor(item);
		const stub = () => stubFor(item);
		while (!loaded() && !stub() && port.pager().hasMore && !port.pager().error && !port.pager().loading && current(item)) {
			const before = port.pager().oldestId;
			await port.loadOlder();
			if (port.pager().oldestId === before) break;
		}
		if (!current(item)) return false;
		if (waiting(item)) return true;
		const run = stub();
		while (!loaded() && run && current(item)) {
			if (waiting(item)) return true;
			if (port.loads()[run.lastId]?.hasMore === false) break;
			await port.loadRun(run);
		}
		if (!current(item)) return false;
		if (!loaded()) {
			if (item.whole) port.missed?.();
			return false;
		}
		chatReplyJump.set(target);
		await tick();
		await new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));
		if (!current(item)) {
			if (get(chatReplyJump) === target) chatReplyJump.set(null);
			return false;
		}
		const element = port.element();
		if (item.whole) {
			chatReplyJump.set(null);
			const row = element?.querySelector<HTMLElement>(`[data-message-id="${CSS.escape(target.messageId)}"]`);
			if (!row) { port.missed?.(); return false; }
			landOnMessage(row);
			// The browser reports this scroll a frame later; until then the chat would still follow its live edge.
			port.holdLandings?.();
			return false;
		}
		const comment = get(messages).find(message => message.id === target.messageId && message.thread_id === threadId)
			?.chat_comments?.find(comment => comment.cid === target.cid && (!destination.user_message_id || comment.user_message_id === destination.user_message_id));
		// The highlight when the comment's text is still in the message; otherwise the detached thread rendered under it.
		const landing = element && comment ? commentLanding(element, target.messageId, comment) : null;
		const mark = landing?.hasAttribute('data-comment-ids') ? landing : null;
		chatReplyJump.set(null);
		if (!landing) return false;
		landing.scrollIntoView({ block: 'center' });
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
		if (!current(pending)) { pending = null; return; }
		if (waiting(pending)) return;
		const item = pending;
		running = true;
		void run(item).then((deferred) => {
			if (pending === item && !deferred) pending = null;
		}).finally(() => {
			running = false;
			if (pending && !waiting(pending)) resume();
		});
	}

	return {
		jump(destination: AttentionDestination) {
			const threadId = get(activeThreadId);
			if (!threadId || !destination.cid || typeof destination.seq !== 'number') return;
			pending = { destination, threadId, generation: port.generation(), version: ++version };
			resume();
		},
		jumpToMessage(message: { threadId: string; messageId: string; seq: number }) {
			port.holdLandings?.();
			pending = { destination: { id: message.messageId, seq: message.seq }, threadId: message.threadId, generation: port.generation(), version: ++version, whole: true };
			resume();
		},
		resume,
		cancel() { ++version; pending = null; },
	};
}
