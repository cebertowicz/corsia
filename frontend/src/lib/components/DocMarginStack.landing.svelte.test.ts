import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { createRawSnippet, flushSync, mount, unmount } from 'svelte';
import DocMarginStack from './DocMarginStack.svelte';
import type { DocComment } from '$lib/stores/docComments';
import type { MarginAnchorSource, MarginComposer } from '$lib/docMarginSource';
import type { MarginLanding } from '$lib/docMarginPlacement';

// Card `a` sits level with its line at 400 and its new reply starts 60 into it; a comment being written sits at 700. The view is 0 to 600.
const card = createRawSnippet<[{ id: string }]>((comment) => ({ render: () => `<div><p>${comment().id}</p><div class="ct-reply" data-reply-id="r"><span class="ct-new">New</span></div></div>` }));
const thread = (id: string) => ({ id, anchor: 'quote', author: 'you', text: id, at: 'now', resolved: false, replies: [] }) as DocComment;
const draft: MarginComposer = { id: 'draft', anchor: () => ({ top: 700 - scrolled }), body: createRawSnippet(() => ({ render: () => '<div>draft</div>' })) } as MarginComposer;
const REPLY_AT = 60;

let component: ReturnType<typeof mount> | null = null;
let now = 0;
let height = 120;
let scrolled = 0;
const observed: Array<() => void> = [];
const resize = () => { observed.forEach((callback) => callback()); flushSync(); };
/** Where the reader sees card `a`: its place in the column, less what was scrolled. */
const cardTop = () => parseFloat(document.querySelector<HTMLElement>('[data-margin-card="a"]')!.style.top) - scrolled;

beforeEach(() => {
	now = 0; height = 120; scrolled = 0; observed.length = 0;
	vi.spyOn(performance, 'now').mockImplementation(() => now);
	vi.spyOn(Element.prototype, 'getClientRects').mockReturnValue([{}] as unknown as DOMRectList);
	vi.spyOn(window, 'requestAnimationFrame').mockImplementation((step) => { step(0); return 0; });
	vi.stubGlobal('ResizeObserver', class { constructor(callback: () => void) { observed.push(callback); } observe() {} unobserve() {} disconnect() {} });
	vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) { return this.dataset.marginCard === 'a' ? height : this.dataset.marginCard ? 100 : 0; });
	const box = Element.prototype.getBoundingClientRect;
	// The box still holds the card where it was drawn before; only the reply's place inside it is read from there.
	vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) { return this.matches('.ct-reply') ? { top: REPLY_AT } as DOMRect : box.call(this); });
});

afterEach(() => {
	if (component) unmount(component);
	component = null;
	document.body.innerHTML = '';
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
});

function open({ selectedId = 'a' as string | null, composer = null as MarginComposer | null, landing = null as MarginLanding | null } = {}) {
	const scroller = document.createElement('div'), column = document.createElement('div'), mark = document.createElement('span');
	scroller.append(column, mark);
	document.body.append(scroller);
	Object.defineProperty(scroller, 'scrollTop', { get: () => scrolled, set: (to: number) => { scrolled = to; } });
	const scrollBy = vi.fn(({ top }: { top: number }) => { scrolled += top; });
	scroller.scrollBy = scrollBy as unknown as typeof scroller.scrollBy;
	mark.getBoundingClientRect = () => ({ top: 400 - scrolled }) as DOMRect;
	column.getBoundingClientRect = () => ({ top: -scrolled, bottom: 0 }) as DOMRect;
	const source: MarginAnchorSource = { scroller: () => scroller, column: () => column, anchor: (id) => (id === 'a' ? mark : null), moved: () => [], resized: () => [], view: () => ({ top: 0, bottom: 600 }) };
	const props = $state({ source, pinned: [thread('a')], selectedId, card, composer, landing });
	component = mount(DocMarginStack, { target: column, props });
	flushSync();
	return { scroller, scrollBy, props };
}

it('puts a landing\'s card in the middle of the view', () => {
	open({ landing: { id: 'a', until: 800 } });
	expect(cardTop()).toBe((600 - 120) / 2);
});

it('follows the card when a comment being written has it make room after it grew', () => {
	open({ composer: draft, landing: { id: 'a', until: 800 } });
	expect(cardTop()).toBe(240);
	// Its replies are drawn a moment later: 500 tall no longer fits between its line and the draft, so the column moves it up.
	height = 500;
	resize();
	expect(parseFloat(document.querySelector<HTMLElement>('[data-margin-card="a"]')!.style.top), 'the card gave way to the draft').toBeLessThan(400);
	expect(cardTop(), 'and is in the middle again').toBe((600 - 500) / 2);
});

it('shows the end of a card taller than the view, where its new reply fits', () => {
	height = 640;
	open({ landing: { id: 'a', until: 800 } });
	expect(cardTop() + 640).toBe(600 - 8);
	expect(cardTop() + REPLY_AT, 'its new reply starts inside the view').toBeGreaterThan(0);
});

it('stops at the first line of a new reply longer than the view', () => {
	height = 2_000;
	open({ landing: { id: 'a', until: 800 } });
	expect(cardTop() + REPLY_AT).toBe(8);
});

it('goes again when a jump picks the card that is already picked', () => {
	const { props } = open();
	now = 2_000;
	scrolled = 5_000;
	props.landing = { id: 'a', until: 2_800 };
	flushSync();
	expect(cardTop()).toBe(240);
});

it.each(['wheel', 'touchmove', 'pointerdown', 'keydown'])('leaves the text to a reader who moves it themselves (%s)', (move) => {
	const { scroller } = open({ landing: { id: 'a', until: 800 } });
	scroller.dispatchEvent(new Event(move));
	scrolled = 10;
	// Still inside the landing's time, and grown.
	now = 100;
	height = 130;
	resize();
	expect(scrolled).toBe(10);
});

it('moves nothing once its time is over, in a column opened later too', () => {
	now = 1_000;
	const { scrollBy } = open({ selectedId: null, landing: { id: 'a', until: 800 } });
	height = 300;
	resize();
	expect(scrolled).toBe(0);
	expect(scrollBy).not.toHaveBeenCalled();
});

it('leaves an ordinary pick to the card\'s end, however long its new reply is: a document card has no landing', () => {
	height = 2_000;
	const { scrollBy } = open();
	expect(scrollBy.mock.calls.map(([to]) => to.top)).toEqual([400 + 2_000 + 8 - 600]);
});
