import { describe, expect, it } from 'vitest';
import type { ChatCommentAnchor } from './chatCommentAnchors';
import { chatComments, itemComments, targetOf } from './commentSource';
import { chatDraftKey } from './stores/commentDraftKeys';
import { parseStoredDraft } from './stores/keptCommentDraftsStorage';

// A chat message never changes once sent, so its comments sit at their offsets. A task or a decision can be reworded, so
// its comments are found by their quote and the text on both sides, and never on words they were not made on.

const item = itemComments({ item: 'decision:d1', root: () => null, onRead: () => {} });

/** The passage as a selection of `quote` in `text` gives it: the whole text on either side. */
function selected(text: string, quote: string, nth = 0): ChatCommentAnchor {
	let from = text.indexOf(quote);
	for (let count = 0; count < nth; count += 1) from = text.indexOf(quote, from + 1);
	return { from_off: from, to_off: from + quote.length, quote, anchor_prefix: text.slice(0, from), anchor_suffix: text.slice(from + quote.length) };
}
const wordsAt = (text: string, at: [number, number] | null) => (at ? text.slice(...at) : null);

describe('what a comment is posted on', () => {
	it('names a chat message by its place in history and an item by its key', () => {
		expect(targetOf({ id: 'm1', seq: 4 })).toEqual({ seq: 4 });
		expect(targetOf({ id: 'task:n1', item: 'task:n1' })).toEqual({ item: 'task:n1' });
		expect(targetOf({ id: 'm1', seq: null })).toBeNull();
		expect(targetOf(undefined)).toBeNull();
	});
});

describe('an item’s passage', () => {
	const text = 'Keep the joint account open until the new card arrives, then close the joint account.';

	it('keeps 32 characters on each side, and a chat’s keeps the whole text', () => {
		const anchor = selected(text, 'new card');
		expect(chatComments.capture(anchor)).toEqual(anchor);
		const kept = item.capture(anchor);
		expect(kept).toMatchObject({ from_off: anchor.from_off, to_off: anchor.to_off, quote: 'new card' });
		expect(kept.anchor_prefix).toBe(anchor.anchor_prefix.slice(-32));
		expect(kept.anchor_suffix).toBe(anchor.anchor_suffix.slice(0, 32));
		expect(kept).not.toHaveProperty('place_not_unique');
	});

	it('is found again where the text before it grew', () => {
		const kept = item.capture(selected(text, 'new card'));
		const reworded = `Please read this first. ${text}`;
		expect(item.find(reworded, kept)).not.toEqual([kept.from_off, kept.to_off]);
		expect(wordsAt(reworded, item.find(reworded, kept))).toBe('new card');
	});

	it('is not found once its own words are cut, though the same words stand elsewhere', () => {
		const twice = 'Close it. The other bank said: Close it.';
		const kept = item.capture(selected(twice, 'Close it.'));
		expect(item.find('The other bank said: Close it.', kept)).toBeNull();
	});

	it('is not left on the same words at the old offsets between different neighbours', () => {
		const before = 'The red card stays. The blue one goes.';
		const kept = item.capture(selected(before, 'card'));
		const after = 'Any old card works. Pick whichever you like.';
		expect(after.slice(kept.from_off, kept.to_off)).toBe('card');
		expect(item.find(after, kept)).toBeNull();
	});

	it('says so when another copy could be taken for it, and is then never searched for', () => {
		const line = 'Yes, and only once you have checked the amount. Pay the bill. ', lines = line + line;
		const kept = item.capture(selected(lines, 'Pay the bill.'));
		expect(kept.place_not_unique).toBe(true);
		// Unchanged text still shows it where it was made; a rewording does not go looking.
		expect(item.find(lines, kept)).toEqual([kept.from_off, kept.to_off]);
		expect(item.find(`First: ${lines}`, kept)).toBeNull();
	});
});

describe('a chat’s passage', () => {
	it('sits at its offsets or nowhere, as before', () => {
		const text = 'One two three';
		const anchor = selected(text, 'two');
		expect(chatComments.find(text, anchor)).toEqual([4, 7]);
		expect(chatComments.find(`Zero ${text}`, anchor)).toBeNull();
	});
});

describe('a kept draft on an item', () => {
	const anchor = item.capture(selected('Once you have checked the whole amount. Pay the bill. Once you have checked the whole amount. Pay the bill.', 'Pay the bill.'));
	const stored = (send: object, place: object) => JSON.stringify({ body: 'why?', tags: [], clientId: 'c1', place, send });
	const place = { from: anchor.from_off, to: anchor.to_off, quote: anchor.quote, prefix: anchor.anchor_prefix, suffix: anchor.anchor_suffix, notUnique: true };

	it('comes back from storage with its item and the mark that it can’t be told apart', () => {
		const chat = { threadId: 't1', messageId: 'decision:d1', item: 'decision:d1', ...anchor };
		const read = parseStoredDraft(stored({ chat }, place));
		expect(read?.send).toEqual({ chat });
		expect(read?.place).toEqual(place);
	});

	it('is refused by storage when it names both a message and an item, or neither', () => {
		const chat = { threadId: 't1', messageId: 'decision:d1', ...anchor };
		expect(parseStoredDraft(stored({ chat: { ...chat, item: 'decision:d1', seq: 3 } }, place))?.send).toBeUndefined();
		expect(parseStoredDraft(stored({ chat }, place))?.send).toBeUndefined();
	});

	it('comes back on its words after a rewording, under the offsets it was kept with', () => {
		const before = 'Until the new card arrives in the post, keep the joint account.';
		const kept = item.capture(selected(before, 'joint'));
		const found = item.resume(`Note. ${before}`, { from_off: kept.from_off, to_off: kept.to_off, place: { from: kept.from_off, to: kept.to_off, quote: kept.quote, prefix: kept.anchor_prefix, suffix: kept.anchor_suffix } });
		expect(found?.at).toEqual([kept.from_off + 6, kept.to_off + 6]);
		expect(found?.anchor).toEqual(kept);
	});

	it('never lends its text to other words that later stand at its offsets', () => {
		const one = item.capture(selected('Keep the joint account.', 'joint')), other = item.capture(selected('Shut the other account.', 'other'));
		expect([other.from_off, other.to_off]).toEqual([one.from_off, one.to_off]);
		expect(chatDraftKey('t1', 'decision:d1', other)).not.toBe(chatDraftKey('t1', 'decision:d1', one));
		// A chat's key is what it was: its message never changes.
		expect(chatDraftKey('t1', 'm1', one)).toBe(`chat:${JSON.stringify(['t1', 'm1', one.from_off, one.to_off])}`);
	});
});

describe('what the reader sees of the text beside the margin column', () => {
	const at = (el: Element, top: number, bottom: number) => { el.getBoundingClientRect = () => new DOMRect(0, top, 100, bottom - top); };
	it('an item’s ends at the control docked over it, or at the scroller’s own end once there is none', () => {
		const box = document.createElement('div');
		box.innerHTML = '<div data-notice-scroll></div><div><section class="rb-dock"></section></div>';
		const scroller = box.querySelector<HTMLElement>('[data-notice-scroll]')!, dock = box.querySelector('.rb-dock')!;
		at(scroller, 50, 800); at(dock, 690, 820);
		expect(item.margin.view(scroller)).toEqual({ top: 50, bottom: 690 });
		dock.remove();
		expect(item.margin.view(scroller)).toEqual({ top: 50, bottom: 800 });
	});
	it('a chat’s ends above the message box', () => {
		const scroller = document.createElement('div');
		at(scroller, 0, 800);
		expect(chatComments.margin.view(scroller)).toEqual({ top: 0, bottom: 700 });
		document.body.append(scroller);
		scroller.style.setProperty('--input-bar-height', '140px');
		expect(chatComments.margin.view(scroller)).toEqual({ top: 0, bottom: 660 });
		scroller.remove();
	});
});
