import { tick } from 'svelte';
import { get } from 'svelte/store';
import { activeThreadId, messages } from '$lib/stores/threads';
import { chatReplyJump } from '$lib/stores/chatReplyJump';
import type { AttentionDestination } from '$lib/api/attentionQueue';
import type { PagerState } from '$lib/messagePager';
import type { RunLoad, RunStub } from '$lib/focusRuns';
import { landingShift } from '$lib/docMarginPlacement';
import { marginCards, replyPlace, transcriptView } from './chatUnreadTargets';
import { newestNewReply } from './comments/newMark';
import { readerPlaced } from './messageListScrollControl';

export type JumpPort = {
	pager: () => PagerState;
	/** The chat's newest page is being read, or could not be: until it is here, nothing says what the chat holds. */
	firstPageMissing: () => boolean;
	runs: () => readonly RunStub[];
	loads: () => Record<string, RunLoad>;
	loadOlder: () => Promise<void>;
	loadRun: (run: RunStub) => Promise<void>;
	element: () => HTMLElement | undefined;
	generation: () => number;
	/** The reader chose where to be: stops this visit's own landings (last read, live edge) and any re-pin already on its way. */
	holdLandings?: () => void;
	/** Picks a comment's card in the margin column, as a press on its highlight does. */
	pickCard?: (commentId: string) => void;
	/** The message asked for is not in the chat, so nothing was gone to. */
	missed?: () => void;
};

type Target = Pick<AttentionDestination, 'id' | 'seq' | 'cid' | 'user_message_id'>;
/**
 * `heldOn` is the pager the chat had when a read the jump needs failed; null while none has.
 * `whole`: the message itself is the target, not a comment on it.
 */
type Item = { destination: Target; threadId: string; generation: number; version: number; heldOn: PagerState | null; whole?: boolean };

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
		// Opening a chat replaces the last one's transcript, sometimes after its message was asked for.
		&& (item.whole || item.generation === port.generation());
	const loadedFor = (item: Item) => get(messages).some(row => row.thread_id === item.threadId && row.id === item.destination.id);
	const stubFor = (item: Item) => port.runs().find(run => run.firstSeq <= item.destination.seq! && item.destination.seq! <= run.lastSeq);
	const neededRun = (item: Item) => loadedFor(item) ? undefined : stubFor(item);
	/** A page or Focus run read the jump needs is in flight or failed; its settling resumes the jump. */
	const waiting = (item: Item) => {
		// Nothing is on screen to leave, so the jump goes on whoever has the page read again.
		if (port.firstPageMissing() && !loadedFor(item)) { item.heldOn = null; return true; }
		const run = neededRun(item);
		const pager = port.pager(), load = run && port.loads()[run.lastId];
		const failed = pager.error || !!load?.error;
		item.heldOn = failed ? pager : null;
		return failed || pager.loading || !!load?.loading;
	};
	/**
	 * Only the person's Retry continues a jump whose read failed. Retry keeps the pager; every re-read of the newest page
	 * swaps it, and clears failures with no word from the person, who may be reading again by then. A chat being opened
	 * swaps it too, and the failure was then the last chat's.
	 */
	const abandoned = (item: Item) => !!item.heldOn && item.heldOn !== port.pager() && item.generation === port.generation();

	async function run(item: Item): Promise<boolean> {
		const { destination, threadId } = item;
		const target = { threadId, messageId: destination.id, seq: destination.seq!, cid: destination.cid };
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
		chatReplyJump.set(null);
		const comment = get(messages).find(message => message.id === target.messageId && message.thread_id === threadId)
			?.chat_comments?.find(comment => comment.cid === target.cid && (!destination.user_message_id || comment.user_message_id === destination.user_message_id));
		// The highlight when the comment's text is still in the message; otherwise its card in the margin column, or the detached thread rendered under the message.
		if (!element || !comment) return false;
		const cards = marginCards(element), landing = replyPlace(element, target.messageId, comment, cards);
		if (!landing) return false;
		const mark = landing.hasAttribute('data-comment-ids') ? landing : null;
		if (landing === cards.get(comment.id)) {
			// A pick can move the card within its stack and draws its replies: pick it, then go to where the new one now sits.
			port.pickCard?.(comment.id);
			await tick();
			if (!current(item)) return false;
			const card = landing.closest('.margin-card') ?? landing;
			element.scrollTop += landingShift(card.getBoundingClientRect(), transcriptView(element), newestNewReply(card)?.getBoundingClientRect() ?? null);
		} else landing.scrollIntoView({ block: 'center' });
		readerPlaced(element);
		// A picked card is marked by its pick, and a message body draws no mark: neither takes one, or the focus.
		if (!mark && !landing.closest('[data-message-id] .chat-comment-thread')) return false;
		landing.focus({ preventScroll: true });
		const landedClass = mark ? 'chat-reply-mark-landed' : 'chat-reply-landed';
		landing.classList.add(landedClass);
		mark?.click();
		const clear = () => landing.classList.remove(landedClass);
		if (matchMedia('(prefers-reduced-motion: reduce)').matches) {
			element.addEventListener('scroll', clear, { once: true });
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
			pending = { destination, threadId, generation: port.generation(), version: ++version, heldOn: null };
			resume();
		},
		jumpToMessage(message: { threadId: string; messageId: string; seq: number }) {
			port.holdLandings?.();
			pending = { destination: { id: message.messageId, seq: message.seq }, threadId: message.threadId, generation: port.generation(), version: ++version, heldOn: null, whole: true };
			resume();
		},
		resume,
		cancel() { ++version; pending = null; },
	};
}
