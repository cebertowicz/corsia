// A chat's kept new comments, the first time the chat is drawn (`ChatCommentSelection`): every pressed one in it, new comment
// or reply, is tried now (`unsentComments`), and one box opens. A pressed draft opens before a typed one, then the one
// furthest down the chat (newest message, then latest passage). It opens on its passage; on a passage that no longer reads as
// kept it opens at its message on no text. There, one whose post is not yet out is refused, with why, and goes nowhere on
// its own; one whose post is out (asked for when the connection came up) reads Sending…, and the server's answer settles
// it. The other typed drafts come back, as before, when their passage is selected.
import { chatCommentDrafts } from '$lib/chatCommentDrafts.svelte';
import { chatTextPoint, targetOf, type ChatCommentAnchor, type CommentTarget } from '$lib/chatCommentAnchors';
import type { CommentRow, CommentSource } from '$lib/commentSource';
import { chatDraftOf, keptCommentDrafts } from '$lib/stores/keptCommentDrafts.svelte';
import { unsentComments } from '$lib/stores/unsentComments.svelte';
import { commentFailure } from './composerSend';
import { messageBody } from './chatUnreadTargets';

/** The box that opens: on its message or item (`on`, as a post names it) and passage, drawn at `rect`; `unplaced` when the passage no longer reads as kept. */
export type ResumedBox = { messageId: string; on: CommentTarget; anchor: ChatCommentAnchor; rect: DOMRect; unplaced?: true };

/** The box around a passage's lines, or null when it draws none. */
export const rangeRect = (range: Range): DOMRect | null => boxAround([...range.getClientRects()]);

/** The one box around these, or null for none. */
export function boxAround(rects: DOMRect[]): DOMRect | null {
	if (!rects.length) return null;
	const { top, bottom, left, right } = rects.reduce((box, rect) => ({
		top: Math.min(box.top, rect.top), bottom: Math.max(box.bottom, rect.bottom),
		left: Math.min(box.left, rect.left), right: Math.max(box.right, rect.right),
	}), { top: Infinity, bottom: -Infinity, left: Infinity, right: -Infinity });
	return new DOMRect(left, top, right - left, bottom - top);
}

/** The drawn body of a message in the transcript under `root`. */
export function bodyOf(root: ParentNode, messageId: string): HTMLElement | null {
	return messageBody(root.querySelector<HTMLElement>(`[data-message-id="${CSS.escape(messageId)}"]`));
}

/** The one kept new comment in this chat whose box opens with it: pressed before typed, then the furthest down. */
function keptToOpen(root: HTMLElement, threadId: string, rows: CommentRow[]) {
	const kept = keptCommentDrafts.keys().flatMap(key => {
		const at = chatDraftOf(key), draft = at?.threadId === threadId ? keptCommentDrafts.get(key) : undefined;
		const message = at && draft?.body.trim() ? rows.find(item => item.id === at.messageId) : undefined;
		const body = message ? bodyOf(root, message.id) : null, on = targetOf(message);
		return at && draft && body && on ? [{ key, at, draft, on, body, pressed: unsentComments.sending(key) }] : [];
	});
	return kept.sort((a, b) => Number(b.pressed) - Number(a.pressed) || (b.on.seq ?? 0) - (a.on.seq ?? 0) || b.at.from_off - a.at.from_off)[0];
}

/**
 * Bring back this chat's kept comments over its drawn transcript `root`: the pressed ones go, and the box to open is
 * returned, or null for none. With `boxFree` false (a box or a thread is open already) none opens, and the pressed still go.
 */
export function resumeKept(root: HTMLElement, threadId: string, rows: CommentRow[], boxFree: boolean, source: CommentSource): ResumedBox | null {
	const chosen = boxFree ? keptToOpen(root, threadId, rows) : undefined;
	const found = chosen && source.resume(chosen.body.textContent ?? '', { ...chosen.at, place: chosen.draft.place, quote: chosen.draft.send?.chat?.quote });
	// Its passage gone and no try of it out yet (none was asked for on this page, as when it opens offline), it is refused
	// here, before anything is sent, and goes nowhere on its own. One whose try is out already is left to the server.
	if (chosen && !found?.at && !unsentComments.started(chosen.key)) {
		keptCommentDrafts.unsend(chosen.key);
		chatCommentDrafts.refused(chosen.key, commentFailure('comment_quote_gone', null, 'comment', 'sent', threadId, chosen.on.item).text, true);
	}
	for (const key of keptCommentDrafts.pressed()) if (keptCommentDrafts.get(key)?.send?.chat?.threadId === threadId) unsentComments.open(key);
	if (!chosen || !found) return null;
	const { key, at: { messageId }, on, body } = chosen, { at, anchor } = found;
	let rect = body.getBoundingClientRect();
	if (at) {
		const range = document.createRange();
		range.setStart(...chatTextPoint(body, at[0])); range.setEnd(...chatTextPoint(body, at[1]));
		rect = rangeRect(range) ?? rect;
	}
	chatCommentDrafts.closedOn(key);
	return { messageId, on, anchor, rect, ...(at ? {} : { unplaced: true as const }) };
}

/** One surface's `resumeKept`: it runs once for each chat it shows, the first time that chat is drawn with its messages. */
export class KeptResume {
	#resumedFor: string | null = null;
	/** The box to open, or null; only the first call for a chat with messages brings its kept comments back. */
	run(root: HTMLElement, threadId: string | null, rows: CommentRow[], boxFree: boolean, source: CommentSource): ResumedBox | null {
		if (!threadId || this.#resumedFor === threadId || !rows.length) return null;
		this.#resumedFor = threadId;
		return resumeKept(root, threadId, rows, boxFree, source);
	}
}
