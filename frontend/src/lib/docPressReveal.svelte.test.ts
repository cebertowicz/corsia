import { afterEach, describe, expect, it, vi } from 'vitest';
import { flushSync } from 'svelte';
import { EditorState } from '@codemirror/state';
import type { EditorView } from '@codemirror/view';

const { pressSpan, visibleRegion, restingTop, releasePlace, keepTextClear, giveBackRoom } = vi.hoisted(() => ({
	pressSpan: vi.fn(), visibleRegion: vi.fn(), restingTop: vi.fn(), releasePlace: vi.fn(), keepTextClear: vi.fn(), giveBackRoom: vi.fn(),
}));
vi.mock('$lib/cm/comment-marks', () => ({ pressSpan }));
vi.mock('$lib/cm/visible-region', () => ({ visibleRegion, restingTop }));
vi.mock('$lib/documentReadingPlace', () => ({ releasePlace }));
// The real raised-sheet record, so the test pulls a sheet up as AdaptiveDrawer does; what keeps the text clear is watched.
vi.mock('$lib/sheetClearance', async (actual) => ({ ...(await actual<typeof import('$lib/sheetClearance')>()), keepTextClear, giveBackRoom }));

import { liftSheetCap, sheetCapped, sheetRaised } from '$lib/sheetClearance';
import { createSheetDrag } from '$lib/sheetDrag.svelte';
import { onSheetMoved } from '$lib/docCommentDrawer';

import { createPressReveal } from './docPressReveal.svelte';

let stop: (() => void) | null = null;
// A view with nothing held beyond its own text, so a highlight's place is read as it is given.
const view = { state: EditorState.create({ doc: '' }), posAtCoords: () => 12 } as unknown as EditorView;
const scroller = document.createElement('div');
const span = { top: 300, bottom: 321, height: 21, regionTop: 100 };

function setup() {
	const state = $state({ sheetUp: true });
	let reveal!: ReturnType<typeof createPressReveal>;
	stop = $effect.root(() => {
		reveal = createPressReveal({
			highlights: () => [{ id: 'c1', from: 10, to: 30 }], view: () => view, coveredBySheet: () => true, scrollTo: vi.fn(), draft: () => null, sheetUp: () => state.sheetUp,
		});
	});
	flushSync();
	return { reveal, state };
}

afterEach(() => {
	stop?.(); stop = null;
	vi.clearAllMocks();
	for (const watched of [keepTextClear, visibleRegion, restingTop]) watched.mockReset();
	vi.useRealTimers();
	vi.unstubAllGlobals();
});

describe('createPressReveal', () => {
	it('keeps the sheet and the pressed text apart, from where the press landed', () => {
		pressSpan.mockReturnValue(span);
		visibleRegion.mockReturnValue({ scroller, band: { top: 100, bottom: 500 } });
		const panel = document.createElement('div');
		const { reveal } = setup();
		reveal.notePress(['c1'], new MouseEvent('click', { detail: 1 }));
		reveal.revealCard({ cause: 'open' }, panel);
		expect(pressSpan).toHaveBeenCalledWith(view, { from: 10, to: 30 }, 12);
		expect(keepTextClear).toHaveBeenCalledWith(panel, { cause: 'open' }, scroller, span, 100, true);
		expect(releasePlace).toHaveBeenCalledWith(view);
	});

	it('moves nothing once the reader pulls the sheet up: not the growth itself, not the keyboard opening after it', () => {
		pressSpan.mockReturnValue(span);
		visibleRegion.mockReturnValue({ scroller, band: { top: 100, bottom: 500 } });
		const panel = document.createElement('div');
		const { reveal } = setup();
		reveal.notePress(['c1'], new MouseEvent('click', { detail: 1 }));
		reveal.revealCard({ cause: 'open' }, panel);
		expect(keepTextClear).toHaveBeenCalledTimes(1);
		liftSheetCap(panel);
		// The sheet's growth (its ResizeObserver tick), then the keyboard opening under Reply (a visual viewport resize): each re-runs the reveal.
		reveal.revealCard({ cause: 'content' }, panel);
		reveal.revealCard({ cause: 'rise' }, panel);
		expect(keepTextClear).toHaveBeenCalledTimes(1);
		expect(releasePlace).toHaveBeenCalledTimes(1);
	});

	it('a tap on the grabber of a short thread under a tall cap raises nothing, so the keyboard opening after it still lifts the text', () => {
		pressSpan.mockReturnValue(span);
		visibleRegion.mockReturnValue({ scroller, band: { top: 100, bottom: 500 } });
		// A short thread: 150 px of content under a 500 px cap, so the cap holds nothing back.
		const panel = document.createElement('div');
		panel.style.setProperty('--drawer-text-cap', '500px');
		panel.getBoundingClientRect = () => ({ top: 702, bottom: 852, left: 0, right: 393, width: 393, height: 150, x: 0, y: 702, toJSON: () => ({}) });
		const { reveal } = setup();
		reveal.notePress(['c1'], new MouseEvent('click', { detail: 1 }));
		reveal.revealCard({ cause: 'open' }, panel);
		// The grabber as AdaptiveDrawer wires it for a sheet with no half detent.
		const onExpand = vi.fn(() => liftSheetCap(panel));
		let drag!: ReturnType<typeof createSheetDrag>;
		const stopDrag = $effect.root(() => { drag = createSheetDrag({ expandable: () => sheetCapped(panel), panel: () => panel, onExpand, onDismiss: vi.fn() }); });
		const handle = document.createElement('div');
		handle.setAttribute('data-drawer-handle', '');
		drag.press({ type: 'pointerdown', clientY: 760, pointerId: 3, button: 0, target: handle, currentTarget: handle, preventDefault: () => {} } as unknown as PointerEvent);
		drag.finish({ type: 'pointerup', clientY: 760, pointerId: 3, button: 0, target: handle, currentTarget: handle, preventDefault: () => {} } as unknown as PointerEvent);
		stopDrag();
		expect(onExpand).not.toHaveBeenCalled();
		expect(sheetRaised(panel)).toBe(false);
		expect(panel.style.getPropertyValue('--drawer-text-cap')).toBe('500px');
		// The keyboard opens under Reply: the band above the sheet shrinks and the reveal runs again.
		reveal.revealCard({ cause: 'rise' }, panel);
		expect(keepTextClear).toHaveBeenCalledTimes(2);
		expect(keepTextClear).toHaveBeenLastCalledWith(panel, { cause: 'rise' }, scroller, span, 100, true);
	});

	it('moves nothing while the reader pulls the grabber up, step by step, nor once a short pull settles back', async () => {
		// The real placement and cap here, so the document's scroll position, its added room below and the sheet's cap are what is checked.
		const actual = await vi.importActual<typeof import('$lib/sheetClearance')>('$lib/sheetClearance');
		keepTextClear.mockImplementation(actual.keepTextClear);
		vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
		const resized: ResizeObserverCallback[] = [];
		vi.stubGlobal('ResizeObserver', class { constructor(callback: ResizeObserverCallback) { resized.push(callback); } observe() {} disconnect() {} });
		// Frames as a browser keeps them: a cancelled one never runs.
		const frames = new Map<number, FrameRequestCallback>();
		let frameId = 0;
		vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => { frames.set(++frameId, callback); return frameId; });
		vi.stubGlobal('cancelAnimationFrame', (id: number) => { frames.delete(id); });
		const flush = () => { const due = [...frames.values()]; frames.clear(); due.forEach((callback) => callback(0)); };
		const doc = document.createElement('div');
		Object.defineProperty(doc, 'scrollHeight', { value: 4000 });
		Object.defineProperty(doc, 'clientHeight', { value: 800 });
		doc.scrollTop = 900;
		doc.style.paddingBottom = '24px';
		// The sheet rests with its top at 500; the pressed text (300-321) sits clear above it.
		let sheetTop = 500;
		pressSpan.mockReturnValue(span);
		visibleRegion.mockImplementation(() => ({ scroller: doc, band: { top: 100, bottom: sheetTop } }));
		restingTop.mockImplementation(() => sheetTop);
		const backdrop = document.createElement('div');
		backdrop.setAttribute('data-adaptive-drawer', '');
		backdrop.getBoundingClientRect = () => new DOMRect(0, 0, 393, 852);
		const panel = document.createElement('div');
		backdrop.append(panel);
		document.body.append(backdrop);
		const { reveal } = setup();
		reveal.notePress(['c1'], new MouseEvent('click', { detail: 1 }));
		const stopMoved = onSheetMoved(panel, (move) => reveal.revealCard(move, panel));
		flush();
		const cap = panel.style.getPropertyValue('--drawer-text-cap');
		// The sheet may grow as far as the text where it stands (its bottom at 321).
		expect(cap).toBe(`${852 - (321 + 16)}px`);
		const kept = keepTextClear.mock.calls.length;
		const pull = () => { resized.forEach((callback) => callback([], {} as ResizeObserver)); flush(); };
		const still = (held = true) => {
			expect(doc.scrollTop).toBe(900);
			expect(doc.style.paddingBottom).toBe('24px');
			expect(panel.style.getPropertyValue('--drawer-text-cap')).toBe(cap);
			if (held) expect(keepTextClear).toHaveBeenCalledTimes(kept);
		};
		const drag = createSheetDrag({ expandable: () => true, panel: () => panel, onExpand: () => liftSheetCap(panel), onDismiss: vi.fn() });
		const handle = document.createElement('div');
		handle.setAttribute('data-drawer-handle', '');
		const at = (type: string, clientY: number) => ({ type, clientY, pointerId: 3, button: 0, target: handle, currentTarget: handle, preventDefault: () => {} }) as unknown as PointerEvent;
		drag.press(at('pointerdown', 760));
		// Each 10 px step grows the sheet over the pressed text before any lift: its top climbs past the text's bottom.
		for (let step = 1; step <= 3; step++) {
			drag.move(at('pointermove', 760 - step * 10));
			sheetTop = 500 - step * 70;
			pull();
			still();
		}
		// Let go under 40 px: the sheet settles back to where the text was placed for it.
		drag.finish(at('pointerup', 730));
		sheetTop = 500;
		pull();
		still();
		// Settled: the reveal held back runs once, against the sheet at rest, and finds the text already placed.
		vi.advanceTimersByTime(300);
		flush();
		still(false);
		expect(keepTextClear).toHaveBeenCalledTimes(2);
		expect(sheetRaised(panel)).toBe(false);
		stopMoved();
		backdrop.remove();
	});

	it('presses the words the reader sees in a file with Windows line endings, not the place the server holds them', async () => {
		const { EditorState } = await import('@codemirror/state');
		const { EditorView } = await import('@codemirror/view');
		const { parseStored, storedTextExtension } = await import('$lib/cm/stored-text');
		pressSpan.mockReturnValue(span);
		visibleRegion.mockReturnValue({ scroller, band: { top: 100, bottom: 500 } });
		// 'TARGET here' is held by the server at 10..21 and drawn by the editor at 8..19.
		const raw = 'one\r\ntwo\r\nTARGET here\r\n', parsed = parseStored(raw);
		const view = new EditorView({ state: EditorState.create({ doc: parsed.text, extensions: storedTextExtension(raw) }), parent: document.body.appendChild(document.createElement('div')) });
		view.posAtCoords = () => 12;
		let reveal!: ReturnType<typeof createPressReveal>;
		const stopRoot = $effect.root(() => {
			reveal = createPressReveal({ highlights: () => [{ id: 'c1', from: 10, to: 21 }], view: () => view, coveredBySheet: () => true, scrollTo: vi.fn(), draft: () => null, sheetUp: () => true });
		});
		reveal.notePress(['c1'], new MouseEvent('click', { detail: 1 }));
		reveal.revealCard({ cause: 'open' }, document.createElement('div'));
		stopRoot();
		expect(pressSpan).toHaveBeenCalledWith(view, { from: 8, to: 19 }, 12);
	});

	it('places nothing for a comment that was not opened by a press, and forgets a press once its sheet is gone, giving back the room it added', () => {
		pressSpan.mockReturnValue(span);
		visibleRegion.mockReturnValue({ scroller, band: { top: 100, bottom: 500 } });
		const { reveal, state } = setup(), panel = document.createElement('div');
		reveal.revealCard({ cause: 'open' }, panel);
		expect(keepTextClear).not.toHaveBeenCalled();
		reveal.notePress(['c1']);
		reveal.revealCard({ cause: 'open' }, panel);
		expect(keepTextClear).toHaveBeenCalledTimes(1);
		state.sheetUp = false; flushSync();
		expect(giveBackRoom).toHaveBeenCalledWith(scroller);
		state.sheetUp = true; flushSync();
		reveal.revealCard({ cause: 'open' }, panel);
		expect(keepTextClear).toHaveBeenCalledTimes(1);
	});

	it('leaves the document the place it holds when only what the sheet holds changed', () => {
		pressSpan.mockReturnValue(span);
		visibleRegion.mockReturnValue({ scroller, band: { top: 100, bottom: 500 } });
		const { reveal } = setup(), panel = document.createElement('div');
		reveal.notePress(['c1']);
		reveal.revealCard({ cause: 'content' }, panel);
		expect(keepTextClear).toHaveBeenCalledWith(panel, { cause: 'content' }, scroller, span, 100, true);
		expect(releasePlace).not.toHaveBeenCalled();
	});
});
