import type { ChatComment as StoredComment } from '$lib/chatCommentTypes';

/**
 * What a comment is on, as its post names it: an agent's chat message by its place in history (`seq`), or a task or a
 * decision by its Activity key (`item`).
 */
export type CommentTarget = { seq: number; item?: undefined } | { item: string; seq?: undefined };

export type ChatComment = ChatCommentAnchor & CommentTarget & {
	id: string;
	/** The commented row's id: the message's, or the item's key. */
	messageId: string;
	note: string;
	/** The draft's one client id, which the server takes the post's input by, so a press again after a restart stores nothing twice. */
	input_id?: string;
	root_user_message_id?: string;
	root_cid?: string;
};

/** What a post names this row by, or null for one no comment can be posted on (a message with no place in history yet). */
export function targetOf(row: { id?: string; seq?: number | null; item?: string } | null | undefined): CommentTarget | null {
	if (row?.item) return { item: row.item };
	return typeof row?.seq === 'number' ? { seq: row.seq } : null;
}

/** Where a comment's text is, in a sentence the person reads: "in the chat", or "in the task" and "in the decision" for one on an item. */
export function commentPlace(item: string | null | undefined): string {
	return `in the ${item?.startsWith('task:') ? 'task' : item?.startsWith('decision:') ? 'decision' : 'chat'}`;
}

/** A comment or reply ready to post: it always carries its draft's client id, the one id its post is stored under. */
export type SendableChatComment = ChatComment & { input_id: string };

/**
 * A comment or reply send that was refused; its message is the sentence the person reads in the box.
 * `final` when no press of the box can send it (its chat is deleted), so the box offers no Retry. `passes` when nothing
 * was refused (no connection, a restart, or a transient HTTP failure): the same post may
 * go on a later try, so a pressed draft is tried again on its own (`unsentComments`) and nothing is said meanwhile.
 */
export class CommentSendRefused extends Error {
	constructor(message: string, readonly final = false, readonly passes = false, readonly retryCode = 'connection') { super(message); }
}

/** The sentence for a send that failed for a cause nobody named. */
export const unknownSendFailure = (noun: 'comment' | 'reply') => `Couldn’t send this ${noun}. Try again.`;

/** The sentence a comment's or reply's box shows for a send that threw: the refusal's own cause, or the generic one when the cause is unknown. */
export function refusalText(error: unknown, noun: 'comment' | 'reply'): string {
	return error instanceof CommentSendRefused ? error.message : unknownSendFailure(noun);
}

export interface ChatCommentAnchor {
	from_off: number;
	to_off: number;
	quote: string;
	anchor_prefix: string;
	anchor_suffix: string;
	/** On a task or a decision: another copy of the words could be taken for these, so a rewording never searches for them. */
	place_not_unique?: boolean;
}

/** The anchor a stored comment or a draft carries, alone. */
export function anchorOf({ from_off, to_off, quote, anchor_prefix, anchor_suffix, place_not_unique }: ChatCommentAnchor): ChatCommentAnchor {
	return { from_off, to_off, quote, anchor_prefix, anchor_suffix, ...(place_not_unique ? { place_not_unique } : {}) };
}

/** Find the DOM point at a rendered-text offset in a chat message body. */
export function chatTextPoint(body: HTMLElement, offset: number): [Node, number] {
	const walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
	let remaining = offset;
	let last: Text | null = null;
	for (let node = walker.nextNode() as Text | null; node; node = walker.nextNode() as Text | null) {
		if (remaining <= node.length) return [node, remaining];
		remaining -= node.length; last = node;
	}
	return last ? [last, last.length] : [body, 0];
}

/**
 * Send a reply to a stored comment: that comment's own anchor plus the new note, in the shape the composer's
 * send takes. When the comment's message is gone or carries no place in history to answer into, say so and
 * reject instead, so every thread the reply was typed in keeps it.
 */
export function sendCommentReply(message: { id: string; seq?: number | null; item?: string } | undefined, comment: StoredComment | undefined, note: string, send: (reply: SendableChatComment) => Promise<void>, inputId: string): Promise<void> {
	const target = targetOf(message);
	if (!message || !comment || !target) {
		const place = message?.item ? commentPlace(message.item).replace('in the', 'on this') : 'in this chat';
		throw new CommentSendRefused(`Couldn’t send this reply because its comment isn’t ${place}. Your reply stays here; comment on the text again.`);
	}
	return send({
		id: crypto.randomUUID(), messageId: message.id, ...target, ...anchorOf(comment), note,
		root_user_message_id: comment.user_message_id, root_cid: comment.cid, input_id: inputId,
	});
}

/** Clip a selection to the first message body and capture its rendered-text coordinates. */
export function clipChatSelection(selection: Selection, body: HTMLElement): { range: Range; anchor: ChatCommentAnchor } | null {
	if (selection.isCollapsed || selection.rangeCount === 0) return null;
	const original = selection.getRangeAt(0);
	if (!body.contains(original.startContainer)) return null;
	const range = original.cloneRange();
	if (!body.contains(range.endContainer)) {
		range.selectNodeContents(body);
		range.setStart(original.startContainer, original.startOffset);
	}
	const raw = range.toString();
	const quote = raw.trim();
	if (!quote) return null;
	const before = document.createRange();
	before.selectNodeContents(body);
	before.setEnd(range.startContainer, range.startOffset);
	const from_off = before.toString().length + raw.length - raw.trimStart().length;
	const to_off = from_off + quote.length;
	const text = body.textContent ?? '';
	return { range, anchor: { from_off, to_off, quote, anchor_prefix: text.slice(0, from_off), anchor_suffix: text.slice(to_off) } };
}
