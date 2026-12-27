// What the comment layer (`ChatCommentSelection`, `ChatThreadSheet`, `ChatCommentThreads`) reads and writes, so one set of
// parts comments on an agent's chat messages and on a task's or a decision's own words. A chat message never changes once
// sent, so its comments sit at their offsets. An item can be reworded, so its comments are found by their quote and the
// text on both sides, as a document's are, and never shown on words they were not made on.
import { getContext, setContext } from 'svelte';
import { writable, type Writable } from 'svelte/store';
import { anchorOf, commentPlace, type ChatCommentAnchor } from '$lib/chatCommentAnchors';
import type { ChatComment } from '$lib/chatCommentTypes';
import { chatAnchorAt, chatPlaceHolds, findPlace, placeOf, placeOfAnchor, uniquePlaceOf, type KeptPlace } from '$lib/keptPlace';
import { refreshChatReplyAttention } from '$lib/stores/chatReplyAttention';
import { messages } from '$lib/stores/threads';

export { targetOf } from '$lib/chatCommentAnchors';

/** One text comments are made on: a chat message, or an item (`item`, its Activity key, which is its `id` too). */
export type CommentRow = { id: string; thread_id?: string | null; seq?: number | null; item?: string; chat_comments?: ChatComment[] | null };

/** What a kept draft on a passage holds of it: `quote` is all a draft kept before its place was has beside its offsets. */
export type KeptPassage = { from_off: number; to_off: number; place?: KeptPlace; quote?: string };

export interface CommentSource {
	/** The commentable texts and their threads. */
	rows: Writable<CommentRow[]>;
	/** The one text this source is for, when it is an item: `rows` can hold others. */
	item?: string;
	/** The element the texts are drawn in and scroll in: nothing outside it is this layer's. `near` is an element beside it. */
	root(near?: HTMLElement): HTMLElement | null;
	/** The rows under the root whose text can be commented on. */
	selector: string;
	/** A selected passage, as a comment on it is posted and kept. */
	capture(selected: ChatCommentAnchor): ChatCommentAnchor;
	/** Where a comment's words are in `text` now, or null when they are not there. */
	find(text: string, anchor: ChatCommentAnchor): [number, number] | null;
	/** The passage a kept draft comes back on: where it is now (`at`, null when its words are gone) and the anchor it is kept under. */
	resume(text: string, kept: KeptPassage): { at: [number, number] | null; anchor: ChatCommentAnchor };
	/** After an answer in this chat was read: what counts unread answers is read again. */
	read(threadId: string): Promise<void> | void;
	/** The line on a thread whose text can't be highlighted. */
	detachedNote: string;
	margin: CommentMargin;
}

/** What the margin column (`ChatMarginColumn`) is drawn beside. */
export type CommentMargin = {
	/** The scroller that holds the texts, which the cards are drawn in and ride. */
	scroller: string;
	/** The column's own name, where it has one. */
	label?: string;
	/** Where the reader sees the scroller's content: a picked card is brought into it. */
	view(scroller: HTMLElement): { top: number; bottom: number };
};

/** An agent's chat, which every comment part uses unless it stands inside an item's (`provideComments`). */
export const chatComments: CommentSource = {
	rows: messages as unknown as Writable<CommentRow[]>,
	root: near => near?.closest('.subagent-conversation')?.querySelector<HTMLElement>('.messages') ?? document.querySelector<HTMLElement>('.messages'),
	selector: '.messages .message.assistant[data-message-id]',
	capture: selected => selected,
	find: (text, { from_off, to_off, quote }) => (text.slice(from_off, to_off) === quote ? [from_off, to_off] : null),
	resume(text, { from_off, to_off, place, quote }) {
		// A draft kept before its place was has only its offsets, which hold while the message reaches them and, when its
		// press kept the quote, still read that quote.
		const holds = place ? chatPlaceHolds(text, place) : to_off <= text.length && (quote === undefined || text.slice(from_off, to_off) === quote);
		return holds ? { at: [from_off, to_off], anchor: chatAnchorAt(text, from_off, to_off) }
			: { at: null, anchor: { from_off, to_off, quote: place?.quote ?? quote ?? '', anchor_prefix: '', anchor_suffix: '' } };
	},
	read: refreshChatReplyAttention,
	detachedNote: 'This text can’t be highlighted in the message.',
	margin: {
		scroller: '.messages',
		label: 'Chat comments',
		// The composer floats over the transcript's lower edge, so a picked card is brought above it.
		view(scroller) {
			const box = scroller.getBoundingClientRect();
			const headerBottom = document.querySelector('.shell-header')?.getBoundingClientRect().bottom ?? box.top;
			return { top: Math.max(box.top, headerBottom), bottom: box.bottom - (parseFloat(getComputedStyle(scroller).getPropertyValue('--input-bar-height')) || 100) };
		},
	},
};

/** The open items' texts and their threads: one row for each item on screen. */
export const itemRows = writable<CommentRow[]>([]);

const anchorOfPlace = ({ from, to, quote, prefix, suffix, notUnique }: KeptPlace): ChatCommentAnchor => anchorOf({
	from_off: from, to_off: to, quote, anchor_prefix: prefix, anchor_suffix: suffix, place_not_unique: notUnique,
});
/** Where a passage of an item is now: where it was made while its words and sides still read there, else the one place that reads as it did. */
function findInItem(text: string, place: KeptPlace): [number, number] | null {
	if (chatPlaceHolds(text, place)) return [place.from, place.to];
	return place.notUnique ? null : findPlace(text, place);
}

/** One open task's or decision's own words. `onRead`: an answer on it was read, so the list's unread counts are stale. */
export function itemComments({ item, root, onRead }: { item: string; root: () => HTMLElement | null; onRead: () => void | Promise<void> }): CommentSource {
	return {
		rows: itemRows,
		item,
		root,
		selector: `[data-comment-row][data-message-id="${item}"]`,
		capture({ from_off, to_off, quote, anchor_prefix, anchor_suffix }) {
			const text = anchor_prefix + quote + anchor_suffix;
			const place = uniquePlaceOf(text, from_off, to_off, quote);
			return anchorOfPlace(place ?? { ...placeOf(text, from_off, to_off, quote), notUnique: true });
		},
		find: (text, anchor) => findInItem(text, placeOfAnchor(anchor)),
		resume(text, { from_off, to_off, place, quote = '' }) {
			const kept = place ?? { from: from_off, to: to_off, quote, prefix: '', suffix: '', notUnique: true as const };
			return { at: findInItem(text, kept), anchor: anchorOfPlace(kept) };
		},
		read: onRead,
		detachedNote: `This text can’t be highlighted ${commentPlace(item)}.`,
		margin: {
			scroller: '[data-notice-scroll]',
			// The item's control is docked over the scroller's lower edge, as tall as what it says.
			view(scroller) {
				const { top, bottom } = scroller.getBoundingClientRect();
				return { top, bottom: Math.min(bottom, scroller.parentElement?.querySelector('.rb-dock')?.getBoundingClientRect().top ?? bottom) };
			},
		},
	};
}

const SOURCE = Symbol('comment source');
/** The rows a source's comments in one chat are on, in order. */
export const rowsOf = (source: CommentSource, rows: CommentRow[], threadId: string | null) =>
	rows.filter(row => row.thread_id === threadId && (!source.item || row.id === source.item));
/** The comment parts inside this component read and write `source` instead of the chat. */
export const provideComments = (source: CommentSource): CommentSource => setContext(SOURCE, source);
export const commentsHere = (): CommentSource => getContext<CommentSource | undefined>(SOURCE) ?? chatComments;

/** Two layers can be on the page: whether words are selected in a commentable text that is not `root`'s, so a layer closing takes neither them nor the focus. */
export function selectingOutside(root: HTMLElement | null): boolean {
	const selection = document.getSelection(), at = selection?.isCollapsed ? null : selection?.anchorNode;
	const text = (at instanceof Element ? at : at?.parentElement)?.closest('[data-message-id]');
	return !!text && !root?.contains(text);
}
