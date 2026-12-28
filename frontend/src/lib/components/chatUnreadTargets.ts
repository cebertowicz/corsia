import type { ChatComment, Message } from '$lib/stores/threads';
import type { AttentionDestination } from '$lib/api/attentionQueue';
import { replySending } from '$lib/chatCommentDelivery';
// The same composition the comment cards use for a quote label: markdown marks out, whitespace flattened, then the shared snippet cut.
import { clean, snippet } from '$lib/cm/widget-cells';
import { plainQuote } from '$lib/plainQuote';
import { newestMark } from './comments/newMark';

/** A comment's quote as an accessible name reads it: cut like a card's quote label and set off in curly quotes, so a screen reader hears where it starts and ends. */
export const quoteLabel = (quote: string) => `“${snippet(clean(plainQuote(quote)))}”`;

export type UnreadTarget = { quote: string; distance: number; destination: AttentionDestination };

/** A comment's painted highlight, the control that opens or picks its thread, in `messageId`'s rows when given. */
export function commentHighlight(root: ParentNode | null | undefined, commentId: string, messageId?: string): HTMLElement | undefined {
	const rows = messageId ? `[data-message-id="${CSS.escape(messageId)}"] ` : '';
	return [...(root?.querySelectorAll<HTMLElement>(`${rows}[data-comment-ids][role="button"]`) ?? [])]
		.find(mark => mark.dataset.commentIds?.split(',').includes(commentId));
}

/** The body a message's text is drawn in, wherever that row is. */
export const messageBody = (row: Element | null | undefined): HTMLElement | null => row?.querySelector<HTMLElement>('.long-message-body, .bubble-content') ?? null;

/**
 * Where a comment is on screen: its painted highlight, or — when the quote no longer matches the
 * message and there is nothing to paint — the detached thread shown under the message, or the message body
 * its text left when the thread is held elsewhere (a card in the transcript's margin column). The first two
 * are focusable, and the reply jumper lands on whichever exists. In Focus a message can draw as two rows
 * (its activity in a run, its text below), so every row carrying its id is searched.
 */
export function commentLanding(root: ParentNode, messageId: string, comment: Pick<ChatComment, 'id'>): HTMLElement | null {
	const rows = `[data-message-id="${CSS.escape(messageId)}"]`;
	return commentHighlight(root, comment.id, messageId)
		?? root.querySelector<HTMLElement>(`${rows} [data-comment-uuid="${CSS.escape(comment.id)}"]`)
		?? [...root.querySelectorAll(rows)].map(messageBody).find(body => body !== null) ?? null;
}

/** The cards drawn in the transcript's margin column, by comment id. A card the column has not placed, or whose column is closed, is not on screen and is left out. */
export const marginCards = (root: ParentNode): Map<string, HTMLElement> =>
	new Map([...root.querySelectorAll<HTMLElement>('.chat-margin.on-canvas .margin-card.placed [data-comment-uuid]')].map(card => [card.dataset.commentUuid!, card]));

/**
 * Where the reader goes for a comment's new reply: its highlight, else its card in the margin column, else what
 * `commentLanding` finds. The jump and the control that offers it both ask here, so a reply is offered by the place it lands on.
 * The column places its cards by `commentLanding`, which therefore never answers with a card.
 */
export const replyPlace = (root: ParentNode, messageId: string, comment: Pick<ChatComment, 'id'>, cards: Map<string, HTMLElement>): HTMLElement | null =>
	commentHighlight(root, comment.id, messageId) ?? cards.get(comment.id) ?? commentLanding(root, messageId, comment);

/** The part of the transcript a reader sees: below the header and above the composer, which both float over it. */
export function transcriptView(root: HTMLElement): { top: number; bottom: number } {
	const bounds = root.getBoundingClientRect();
	const header = document.querySelector<HTMLElement>('.shell-header')?.getBoundingClientRect();
	const composer = root.closest('.chat-content')?.querySelector<HTMLElement>('.input-floater')?.getBoundingClientRect();
	return { top: Math.max(bounds.top, header?.bottom ?? bounds.top), bottom: Math.min(bounds.bottom, composer?.top ?? bounds.bottom) };
}

/** Find the nearest unread reply on each side of the transcript viewport, by the place a jump to it lands on. */
export function unreadTargets(root: HTMLElement, messages: Message[], threadId: string | null) {
	const { top: visibleTop, bottom: visibleBottom } = transcriptView(root);
	let above: UnreadTarget | null = null;
	let below: UnreadTarget | null = null;
	let count = 0;
	const cards = marginCards(root);
	let hidden: { quote: string; seq: number; destination: AttentionDestination } | null = null;
	for (const message of messages) {
		if (message.thread_id !== threadId || !message.chat_comments?.length) continue;
		for (const comment of message.chat_comments) {
			const unreadCount = comment.answers.filter(answer => answer.author_kind === 'agent' && answer.unread).length;
			if (!threadId || !unreadCount || replySending(comment)) continue;
			count += unreadCount;
			// A jump needs the message's place in history, so a comment that cannot carry one is counted but not selected.
			if (!comment.cid || typeof message.seq !== 'number') continue;
			const destination: AttentionDestination = { pane: 'chat-replies', id: message.id, seq: message.seq, cid: comment.cid, user_message_id: comment.user_message_id };
			const element = replyPlace(root, message.id, comment, cards);
			// Loaded but not drawn, inside a collapsed run: the reply jumper opens the run, so it is still a destination.
			if (!element) { hidden ??= { quote: comment.quote, seq: message.seq, destination }; continue; }
			// A card can be longer than the view, so what counts as seen is its New mark, not the card.
			const rect = (element === cards.get(comment.id) ? newestMark(element) ?? element : element).getBoundingClientRect();
			if (rect.bottom < visibleTop) {
				const target = { quote: comment.quote, distance: visibleTop - rect.bottom, destination };
				if (!above || target.distance < above.distance) above = target;
			} else if (rect.top > visibleBottom) {
				const target = { quote: comment.quote, distance: rect.top - visibleBottom, destination };
				if (!below || target.distance < below.distance) below = target;
			}
		}
	}
	if (hidden && !above && !below) {
		// Nothing drawn either side: point at the hidden one, above or below by its place in history against the first row in view.
		const first = [...root.querySelectorAll<HTMLElement>('[data-message-seq]')].find(row => row.getBoundingClientRect().bottom > visibleTop);
		const target = { quote: hidden.quote, distance: 0, destination: hidden.destination };
		if (first && hidden.seq < Number(first.dataset.messageSeq)) above = target;
		else below = target;
	}
	return { above, below, count };
}
