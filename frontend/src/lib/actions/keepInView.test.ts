import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { keepInView } from './keepInView';
import { onReaderPlaced } from '$lib/components/messageListScrollControl';

// A sheet's scroller whose visible height can shrink while its content stays put, a card at the end of that content,
// and the card's reply field. Geometry is in content pixels; the scroller's top sits at a fixed place on screen.
const SCROLLER_TOP = 569;
const CONTENT = 497;
const CARD = { top: 306, bottom: 497 };
const FIELD_BOTTOM = 490;

let height = 497;
let scrollTop = 0;
const observers = new Map<Element, () => void>();

beforeEach(() => {
	height = 497;
	scrollTop = 0;
	observers.clear();
	vi.stubGlobal('ResizeObserver', class {
		constructor(private callback: () => void) {}
		observe(target: Element) { observers.set(target, this.callback); }
		disconnect() {}
	});
	vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => { callback(0); return 1; });
	vi.stubGlobal('cancelAnimationFrame', () => {});
});
afterEach(() => {
	vi.unstubAllGlobals();
	document.body.replaceChildren();
});

const onScreen = (contentY: number) => SCROLLER_TOP + contentY - scrollTop;

function sheet() {
	const owner = document.createElement('div');
	owner.style.overflowY = 'auto';
	Object.defineProperty(owner, 'clientHeight', { get: () => height });
	Object.defineProperty(owner, 'scrollTop', { get: () => scrollTop, set: (value: number) => { scrollTop = value; } });
	owner.getBoundingClientRect = () => ({ top: SCROLLER_TOP, bottom: SCROLLER_TOP + height }) as DOMRect;
	const card = document.createElement('div');
	card.getBoundingClientRect = () => ({ top: onScreen(CARD.top), bottom: onScreen(CARD.bottom), height: CARD.bottom - CARD.top }) as DOMRect;
	// The browser's nearest-edge scroll: a card below the scroller's end lands with its bottom on that end.
	const reveals = vi.fn(() => { scrollTop = Math.max(0, Math.min(CONTENT - height, CARD.bottom - height)); });
	card.scrollIntoView = reveals;
	const field = document.createElement('textarea');
	field.getBoundingClientRect = () => ({ top: onScreen(FIELD_BOTTOM - 40), bottom: onScreen(FIELD_BOTTOM), height: 40 }) as DOMRect;
	card.append(field);
	owner.append(card);
	document.body.append(owner);
	const shrink = (to: number) => { height = to; observers.get(owner)?.(); };
	return { owner, card, field, reveals, shrink };
}

describe('keepInView', () => {
	it('keeps a focused draft action row visible by scrolling only its owner as the sheet shrinks and the field grows', () => {
		const { owner, card, field, reveals, shrink } = sheet();
		const actions = document.createElement('div');
		let actionBottom = 497;
		actions.getBoundingClientRect = () => ({ top: onScreen(actionBottom - 44), bottom: onScreen(actionBottom), height: 44 }) as DOMRect;
		card.append(actions);
		const viewport = Object.assign(new EventTarget(), { height: 2000, offsetTop: 0 });
		vi.stubGlobal('visualViewport', viewport);
		field.focus();
		const action = keepInView(field, { enabled: true, alsoShow: actions });
		// The row already fits at the wider size, so the owner's scroll stays put.
		action.update({ enabled: true, alsoShow: actions });
		expect(scrollTop).toBe(0);
		shrink(290);
		expect(scrollTop).toBe(207);
		expect(actions.getBoundingClientRect().bottom).toBe(owner.getBoundingClientRect().bottom);
		actionBottom += 20;
		observers.get(field)?.();
		expect(scrollTop).toBe(227);
		expect(reveals).not.toHaveBeenCalled();
		field.blur();
		actionBottom += 20;
		observers.get(field)?.();
		expect(scrollTop).toBe(227);
		action.destroy();
	});

	it('reveals the row when only the field top inset must clip, but keeps the field priority beyond it', () => {
		height = 100;
		const { owner, card, field } = sheet();
		field.style.borderTopWidth = '1px';
		field.style.paddingTop = '7px';
		const actions = document.createElement('div');
		let actionBottom = 551.5;
		actions.getBoundingClientRect = () => ({ top: onScreen(actionBottom - 44), bottom: onScreen(actionBottom), height: 44 }) as DOMRect;
		card.append(actions);
		vi.stubGlobal('visualViewport', Object.assign(new EventTarget(), { height: 2000, offsetTop: 0 }));
		field.focus();
		field.scrollIntoView = vi.fn();
		const action = keepInView(field, { enabled: true, alsoShow: actions });
		action.update({ enabled: true, alsoShow: actions });
		expect(actions.getBoundingClientRect().bottom).toBe(owner.getBoundingClientRect().bottom);
		expect(field.getBoundingClientRect().top + 8).toBeGreaterThanOrEqual(owner.getBoundingClientRect().top);
		expect(field.scrollIntoView).not.toHaveBeenCalled();
		actionBottom += 10;
		field.dispatchEvent(new Event('input'));
		expect(field.scrollIntoView).toHaveBeenCalled();
		action.destroy();
	});

	it('reveals the field instead of the action row when the two do not fit, including an edit in the middle', () => {
		height = 60;
		const { card, field } = sheet();
		const actions = document.createElement('div');
		actions.getBoundingClientRect = () => ({ top: onScreen(496), bottom: onScreen(540), height: 44 }) as DOMRect;
		card.append(actions);
		vi.stubGlobal('visualViewport', Object.assign(new EventTarget(), { height: 2000, offsetTop: 0 }));
		field.value = 'a long draft';
		field.focus();
		field.setSelectionRange(3, 3);
		field.scrollIntoView = vi.fn();
		const action = keepInView(field, { enabled: true, alsoShow: actions });
		action.update({ enabled: true, alsoShow: actions });
		expect(field.scrollIntoView).toHaveBeenCalled();
		vi.mocked(field.scrollIntoView).mockClear();
		field.dispatchEvent(new Event('input'));
		expect(field.scrollIntoView).toHaveBeenCalled();
		action.destroy();
	});

	it('gives up the room it leaves clear under a field only as far as the field itself needs it', () => {
		const clearance = (room: number) => {
			height = room;
			const { field } = sheet();
			const action = keepInView(field, { enabled: false, clearAfter: 70 });
			action.update({ enabled: true, clearAfter: 70 });
			const margin = parseFloat(field.style.scrollMarginBlockEnd);
			action.destroy();
			document.body.replaceChildren();
			return margin;
		};
		// The field is 40px tall: with 100px of room it leaves 60px, not 70, so the whole field stays in view.
		expect(clearance(100)).toBe(60);
		expect(clearance(497)).toBe(70);
		// A field taller than the room keeps the whole clearance, so its end and the line under it show.
		expect(clearance(30)).toBe(70);
	});

	it('gives up the end margin the field\'s own CSS asks for the same way, so a field that fits is never cut at its top', () => {
		const clearance = (room: number) => {
			height = room;
			const { field } = sheet();
			// jsdom computes no scroll margins, so the field's stylesheet margin (ReplyField's 4px) is read through a stub.
			const computed = window.getComputedStyle;
			const spy = vi.spyOn(window, 'getComputedStyle').mockImplementation((element, pseudo) => {
				const real = computed(element, pseudo);
				return element === field ? new Proxy(real, { get: (target, key) => key === 'scrollMarginBlockEnd' ? '4px' : Reflect.get(target, key) }) : real;
			});
			const action = keepInView(field, { enabled: false });
			spy.mockRestore();
			action.update({ enabled: true });
			const margin = parseFloat(field.style.scrollMarginBlockEnd);
			action.destroy();
			document.body.replaceChildren();
			return margin;
		};
		// A 40px field in 41.5px of room keeps one whole pixel under it, not four.
		expect(clearance(41.5)).toBe(1);
		expect(clearance(497)).toBe(4);
		expect(clearance(30)).toBe(4);
	});

	it('keeps a picked card in view while its sheet shrinks, though its own scroll is read only after a further shrink', () => {
		const { owner, card, field, reveals, shrink } = sheet();
		const action = keepInView(field, { enabled: false, whole: card });
		action.update({ enabled: true, whole: card });
		expect(reveals).toHaveBeenCalledTimes(1);
		shrink(290);
		expect(reveals).toHaveBeenCalledTimes(2);
		// The sheet shrinks again before the scroll event of that reveal is dispatched, so the event reads the field
		// below the end. That scroll was this action's own, not the person's.
		height = 267;
		owner.dispatchEvent(new Event('scroll'));
		shrink(267);
		expect(reveals).toHaveBeenCalledTimes(3);
		expect(field.getBoundingClientRect().bottom).toBeLessThanOrEqual(owner.getBoundingClientRect().bottom);
		action.destroy();
	});

	it('leaves a person who scrolled away from the field where they are when the sheet resizes', () => {
		height = 290;
		const { owner, card, field, reveals, shrink } = sheet();
		const action = keepInView(field, { enabled: false, whole: card });
		action.update({ enabled: true, whole: card });
		expect(reveals).toHaveBeenCalledTimes(1);
		scrollTop = 0;
		owner.dispatchEvent(new Event('scroll'));
		shrink(290);
		expect(reveals).toHaveBeenCalledTimes(1);
		action.destroy();
	});

	// A scroll the browser makes on its own after a sheet's last shrink reads the field as below the end (the sheet is
	// 290 tall, the field's end is at 490), and the resize that follows is the last one: the reveal that would correct it
	// must still run when the field has focus, and must not when the person is reading elsewhere.
	const scrolledByTheBrowserThenResized = (focused: boolean) => {
		height = 290;
		const { owner, card, field, reveals, shrink } = sheet();
		const action = keepInView(field, { enabled: false, whole: card });
		action.update({ enabled: true, whole: card });
		expect(reveals).toHaveBeenCalledTimes(1);
		if (focused) field.focus();
		expect(document.activeElement === field).toBe(focused);
		scrollTop = 0;
		owner.dispatchEvent(new Event('scroll'));
		shrink(290);
		action.destroy();
		return reveals;
	};

	it('brings a focused field back on a resize even after a scroll of the browser\'s own read it as out of view', () => {
		expect(scrolledByTheBrowserThenResized(true)).toHaveBeenCalledTimes(2);
	});

	it('does not bring an unfocused field back on that same resize', () => {
		expect(scrolledByTheBrowserThenResized(false)).toHaveBeenCalledTimes(1);
	});

	it('brings the field back when the person types at its end, and not when they type inside it', () => {
		height = 290;
		const { owner, card, field, reveals } = sheet();
		const action = keepInView(field, { enabled: false, whole: card });
		action.update({ enabled: true, whole: card });
		expect(reveals).toHaveBeenCalledTimes(1);
		scrollTop = 0;
		owner.dispatchEvent(new Event('scroll'));
		field.value = 'a reply in progress';
		field.setSelectionRange(2, 2);
		field.dispatchEvent(new Event('input'));
		expect(reveals).toHaveBeenCalledTimes(1);
		field.setSelectionRange(field.value.length, field.value.length);
		field.dispatchEvent(new Event('input'));
		expect(reveals).toHaveBeenCalledTimes(2);
		action.destroy();
	});

	it('keeps a sheet\'s field above the keyboard: a visual viewport resize brings it back', () => {
		const { card, field, reveals } = sheet();
		const viewport = new EventTarget();
		vi.stubGlobal('visualViewport', viewport);
		const action = keepInView(field, { enabled: false, whole: card });
		action.update({ enabled: true, whole: card });
		expect(reveals).toHaveBeenCalledTimes(1);
		viewport.dispatchEvent(new Event('resize'));
		expect(reveals).toHaveBeenCalledTimes(2);
		action.destroy();
	});

	it('never scrolls the chat transcript a margin card sits in for its own or the viewport\'s change of size, only for the field growing', () => {
		const { owner, card, field, reveals, shrink } = sheet();
		owner.setAttribute('data-reading-scroller', '');
		const viewport = new EventTarget();
		vi.stubGlobal('visualViewport', viewport);
		const action = keepInView(field, { enabled: false, whole: card });
		action.update({ enabled: true, whole: card });
		expect(reveals).toHaveBeenCalledTimes(1);
		// Something below the text grows (the composer, an attention stack) and the transcript's view shrinks.
		shrink(290);
		viewport.dispatchEvent(new Event('resize'));
		expect(reveals).toHaveBeenCalledTimes(1);
		// The reader's own field grows as they type.
		observers.get(field)?.();
		expect(reveals).toHaveBeenCalledTimes(2);
		action.destroy();
	});

	/** A reading scroller (the chat transcript) holding a margin card's field, and a visual viewport whose height the keyboard takes from. */
	function readingWithKeyboard() {
		const parts = sheet();
		parts.owner.setAttribute('data-reading-scroller', '');
		const viewport = Object.assign(new EventTarget(), { height: 1100, offsetTop: 0 });
		vi.stubGlobal('visualViewport', viewport);
		const action = keepInView(parts.field, { enabled: false, whole: parts.card });
		action.update({ enabled: true, whole: parts.card });
		const keyboardUp = (to: number) => { viewport.height = to; viewport.dispatchEvent(new Event('resize')); };
		return { ...parts, action, keyboardUp };
	}

	it('brings a focused margin field back by the least scroll when the keyboard comes up over it', () => {
		const { field, action, keyboardUp } = readingWithKeyboard();
		expect(scrollTop).toBe(0);
		field.focus();
		// The field ends at 1059 on screen; the keyboard leaves 700 of the viewport.
		keyboardUp(700);
		expect(field.getBoundingClientRect().bottom).toBe(700);
		expect(scrollTop).toBe(359);
		action.destroy();
	});

	it('tells the transcript it placed the reader, for typing and for the keyboard, and only when it moved the transcript', () => {
		const { owner, field, action, keyboardUp } = readingWithKeyboard();
		const placed = vi.fn();
		const stop = onReaderPlaced(owner, placed);
		field.focus();
		field.dispatchEvent(new Event('input'));
		expect(placed).not.toHaveBeenCalled(); // the field was in view already
		scrollTop = 100; // a streaming reply carried the field off
		field.dispatchEvent(new Event('input'));
		expect(scrollTop).toBe(0);
		expect(placed).toHaveBeenCalledTimes(1);
		keyboardUp(700);
		expect(scrollTop).toBe(359);
		expect(placed).toHaveBeenCalledTimes(2);
		stop();
		action.destroy();
	});

	it('moves nothing when the viewport shrinks with no field focused, grows, or the transcript shrinks for another reason', () => {
		const { field, shrink, action, keyboardUp } = readingWithKeyboard();
		keyboardUp(700);
		expect(scrollTop).toBe(0);
		field.focus();
		// The viewport grows back (the keyboard going down): nothing moves.
		keyboardUp(1100);
		expect(scrollTop).toBe(0);
		// The composer or an attention stack grows and the transcript's view shrinks, with the field focused.
		shrink(290);
		expect(scrollTop).toBe(0);
		action.destroy();
	});
});

/** A scroller holding a field and, below it, a sticky row pinned to the scroller's bottom. */
function pinnedScroller(pinnedHeight: number | null) {
	const owner = document.createElement('div');
	owner.style.overflowY = 'auto';
	const field = document.createElement('textarea');
	owner.append(field);
	if (pinnedHeight !== null) {
		const pin = document.createElement('div');
		pin.setAttribute('data-pin-bottom', '');
		pin.style.position = 'sticky';
		Object.defineProperty(pin, 'offsetHeight', { value: pinnedHeight });
		owner.append(pin);
	}
	document.body.append(owner);
	return { owner, field };
}


describe('keepInView with a pinned bottom row', () => {
	it('leaves the height of a sticky [data-pin-bottom] row clear at the scroller\'s bottom, for the browser\'s caret reveal too', () => {
		const { owner, field } = pinnedScroller(52);
		const action = keepInView(field, { enabled: true });
		action.update({ enabled: true });
		expect(owner.style.scrollPaddingBottom).toBe('52px');
		action.destroy();
		expect(owner.style.scrollPaddingBottom).toBe('');
	});

	it('adds no scroll padding when nothing is pinned', () => {
		const { owner, field } = pinnedScroller(null);
		const action = keepInView(field, { enabled: true });
		action.update({ enabled: true });
		expect(owner.style.scrollPaddingBottom).toBe('');
		action.destroy();
	});
	it('scrolls the scroller by what is left when a reveal still ends the field under the pinned row', () => {
		const { owner, field } = pinnedScroller(52);
		let top = 0;
		Object.defineProperty(owner, 'scrollTop', { get: () => top, set: (value: number) => { top = value; } });
		owner.getBoundingClientRect = () => ({ top: 0, bottom: 420, height: 420 }) as DOMRect;
		// scrollIntoView left the field's end at 400, 32 px under the row that covers 368 to 420.
		field.getBoundingClientRect = () => ({ top: 100, bottom: 400 - top, height: 300 }) as DOMRect;
		field.scrollIntoView = vi.fn();
		const action = keepInView(field, { enabled: true });
		action.update({ enabled: true });
		expect(top).toBe(32);
		action.destroy();
	});
	it('counts the scroller\'s bottom padding and border, since a sticky row sticks inside them', () => {
		const { owner, field } = pinnedScroller(52);
		owner.style.paddingBottom = '12px';
		owner.style.borderBottom = '1px solid';
		let top = 0;
		Object.defineProperty(owner, 'scrollTop', { get: () => top, set: (value: number) => { top = value; } });
		owner.getBoundingClientRect = () => ({ top: 0, bottom: 420, height: 420 }) as DOMRect;
		// The row covers 355 to 407 (12 px padding and a 1 px border under it): a field ending at 390 is under it.
		field.getBoundingClientRect = () => ({ top: 100, bottom: 390 - top, height: 290 }) as DOMRect;
		field.scrollIntoView = vi.fn();
		const action = keepInView(field, { enabled: true });
		action.update({ enabled: true });
		expect(owner.style.scrollPaddingBottom).toBe('64px');
		expect(top).toBe(35);
		action.destroy();
	});
});
