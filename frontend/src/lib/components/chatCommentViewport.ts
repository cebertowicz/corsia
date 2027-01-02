/** Where a commented passage can be seen in the transcript: below the shell header, above the chat composer or a comment sheet. */
import { restingTop } from '$lib/cm/visible-region';
import { onSheetMoved } from '$lib/docCommentDrawer';
import { capSheetAboveText, giveBackRoom, placeAboveSheet, sheetRaised } from '$lib/sheetClearance';
import { readerPlaced } from './messageListScrollControl';

/** The part of the transcript a popover may cover: under the header and above the chat composer. */
export function transcriptBounds(root: HTMLElement | null): DOMRect | null {
	if (!root) return null;
	const box = root.getBoundingClientRect();
	const header = root.ownerDocument.querySelector('.shell-header')?.getBoundingClientRect();
	const composer = root.closest('.chat-content')?.querySelector('.input-floater')?.getBoundingClientRect();
	const top = Math.max(box.top, header?.bottom ?? box.top);
	const bottom = Math.min(box.bottom, composer?.top ?? box.bottom);
	return new DOMRect(box.left, top, box.width, Math.max(0, bottom - top));
}

/** Where the chat's scroll arrow is drawn now, for a box at the transcript's foot to sit above; null while it isn't shown. */
export function scrollArrowRect(root: HTMLElement | null): DOMRect | null {
	return root?.closest('.chat-content')?.querySelector('.chat-scroll-control')?.getBoundingClientRect() ?? null;
}

/**
 * The height the comment-writing sheet needs for its field and both buttons, from the styles that set each part. In a window too short for it at a
 * sheet's usual share, the sheet takes this much. AdaptiveDrawer.svelte: 1 border, 22 grabber row (8 + 2 + 4 + 8), 50 heading row (44 Close + 6).
 * CommentComposer.svelte: 44 field, 8 gap, 44 buttons. The body's padding under the buttons scrolls.
 */
const WRITING_SHEET_LEAST = 1 + 22 + 50 + 44 + 8 + 44;

/**
 * Keeps the passage in view while a sheet (the comment-writing sheet, or an opened comment's) is open over the transcript: the one owner of
 * that for chat. `capText`, when it returns the pressed text (an opened comment's sheet), first caps the sheet's height to leave that text
 * room above it; the writing sheet is not capped. Opening brings the passage into the space between the header and the sheet; a later move of the sheet (the keyboard, its
 * content settling) only lifts it out from under the sheet; once the reader pulls a capped sheet up, nothing moves the transcript for it.
 * Returns the stop, which gives back any room added below the transcript.
 */
export function keepAboveSheet(panel: HTMLElement | null, scroller: () => HTMLElement | null, passage: () => DOMRect | null, capText?: () => DOMRect | null): () => void {
	let held: HTMLElement | null = null;
	if (!capText) panel?.style.setProperty('--drawer-least', `${WRITING_SHEET_LEAST}px`);
	const stop = onSheetMoved(panel, opening => {
		const el = scroller(), text = passage();
		if (!panel || !el || !text || sheetRaised(panel)) return;
		const regionTop = transcriptBounds(el)?.top ?? el.getBoundingClientRect().top;
		const pressed = capText?.();
		if (pressed) capSheetAboveText(panel, { height: pressed.height, regionTop });
		const sheetTop = restingTop(panel);
		if (sheetTop === null) return;
		held = el;
		const from = el.scrollTop;
		placeAboveSheet(el, text, { top: regionTop, sheetTop }, opening);
		if (el.scrollTop !== from) readerPlaced(el);
	});
	return () => { stop(); if (held) giveBackRoom(held); };
}
