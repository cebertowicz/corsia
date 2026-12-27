import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { EditorView } from '@codemirror/view';
import { captureDocumentPlace, dispatchKeepingPlace, heldPlace, holdPlace, keepPlaceWhenEditorMoves, placeAnchorAt, releasePlace } from './documentReadingPlace';
import { documentRestorer, restoreDocumentPlace } from './documentImagePlace';
import { NEAR_BOTTOM_PX } from './nearBottom';
import readingSource from './documentReadingPlace.ts?raw';
import imageSource from './documentImagePlace.ts?raw';
import marginSource from './docMarginHold.svelte.ts?raw';

let root: HTMLElement;
// Editors `pane` made. A live editor's resize timer asks for a frame after the test, when jsdom has none left to give.
const views: EditorView[] = [];

beforeEach(() => {
	root = document.createElement('div');
	document.body.appendChild(root);
});
afterEach(() => {
	const rangeLayout = Range.prototype as Partial<Pick<Range, 'getClientRects' | 'getBoundingClientRect'>>;
	delete rangeLayout.getClientRects;
	delete rangeLayout.getBoundingClientRect;
	for (const view of views.splice(0)) view.destroy();
	root.remove();
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
});

const flush = () => new Promise<void>((resolve) => setTimeout(resolve, 0));
const IMAGE = '![Mock screen](shots/screen.png)';
const numbered = (lines: number, image?: number) =>
	Array.from({ length: lines }, (_, i) => (i === image ? IMAGE : `Line ${i}`)).join('\n');

/**
 * A document pane on a model screen. The pane is laid out `top` px down the page (0, or below a status banner, which takes
 * its height from the pane's), and the page is scrolled `page` px (a phone keyboard scrolling the page to show the caret),
 * so the pane's top edge is on screen at `top - page`. Its header is `header` px tall and the editor's scroller fills the
 * rest of its `height`. jsdom has no layout, so CodeMirror keeps its estimated line heights and the model lays the text
 * by them: a line is on screen at the scroller's top, less the offset, plus the line's height-map top. A frame
 * runs as a browser runs one: scroll events, animation-frame callbacks (with the microtasks after each), layout (which
 * clamps the offset to the scroll range), resize observations, paint. A page change made in a task before the frame is
 * laid out before its scroll events, so a clamp it causes is seen as a scroll before the resize observation. `painted` is
 * where the reader's line was on screen, in viewport pixels, at each paint.
 */
function pane({ lines = 400, header = 49, height = 600, image }: { lines?: number; header?: number; height?: number; image?: number } = {}) {
	const frameEl = document.createElement('div');
	frameEl.className = 'doc';
	root.appendChild(frameEl);
	const screen = { top: 0, page: 0, header, height, offset: 0, width: 800, contentWidth: 800 };
	/** Where the scroller's top edge is on screen, and how tall it is. */
	const edge = () => screen.top - screen.page + screen.header;
	const inner = () => screen.height - screen.top - screen.header;
	// The browser keeps whole pixels of a laid-out offset; jsdom lays nothing out.
	Object.defineProperty(frameEl, 'offsetTop', { configurable: true, get: () => Math.round(screen.top) });
	let scrolled = false;
	let queued: FrameRequestCallback[] = [];
	vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => queued.push(callback));
	vi.stubGlobal('cancelAnimationFrame', () => {});
	// jsdom has no range geometry; CodeMirror reads it to scroll a position into view.
	const rangeLayout = Range.prototype as Partial<Pick<Range, 'getClientRects' | 'getBoundingClientRect'>>;
	rangeLayout.getClientRects = () => [] as unknown as DOMRectList;
	rangeLayout.getBoundingClientRect = () => ({ top: 0, bottom: 0, left: 0, right: 0, width: 0, height: 0 }) as DOMRect;
	const observers: { callback: () => void; targets: Element[] }[] = [];
	vi.stubGlobal('ResizeObserver', class {
		targets: Element[] = [];
		constructor(public callback: () => void) { observers.push(this); }
		observe(el: Element) { this.targets.push(el); }
		disconnect() { observers.splice(observers.indexOf(this), 1); }
	});
	const view = new EditorView({ doc: numbered(lines, image), parent: frameEl, dispatchTransactions: dispatchKeepingPlace });
	views.push(view);
	const scroller = view.scrollDOM;
	// The theme's least height of the text: the pane's, and the room to hold a short one still.
	const tall = () => Math.max(view.contentHeight, inner() + (Number.parseFloat(scroller.style.getPropertyValue('--reading-room')) || 0));
	const max = () => tall() - inner();
	Object.defineProperties(scroller, {
		scrollHeight: { configurable: true, get: tall },
		clientHeight: { configurable: true, get: () => inner() },
		clientWidth: { configurable: true, get: () => screen.width },
		scrollTop: {
			configurable: true,
			get: () => screen.offset,
			// The browser keeps whole pixels of an offset, inside the scroll range.
			set: (value: number) => { screen.offset = Math.round(Math.min(max(), Math.max(0, value))); scrolled = true; },
		},
	});
	Object.defineProperty(view.contentDOM, 'clientWidth', { configurable: true, get: () => screen.contentWidth });
	// Zero-sized boxes keep CodeMirror on its estimated heights; only the tops matter here.
	const box = (top: number) => ({ top, bottom: top, left: 0, right: 0, width: 0, height: 0, x: 0, y: top, toJSON: () => ({}) }) as DOMRect;
	vi.spyOn(frameEl, 'getBoundingClientRect').mockImplementation(() => box(screen.top - screen.page));
	vi.spyOn(scroller, 'getBoundingClientRect').mockImplementation(() => box(edge()));
	vi.spyOn(view.contentDOM, 'getBoundingClientRect').mockImplementation(() => box(edge() - screen.offset));
	const stop = keepPlaceWhenEditorMoves(view);

	/** Where the line reading `text` starts on screen. */
	const onScreen = (text: string) => {
		const at = view.state.doc.toString().split('\n').indexOf(text);
		return view.documentTop + view.lineBlockAt(view.state.doc.line(at + 1).from).top;
	};
	let reading = '';
	/** Records where the line reading `text` is at each paint from now on. */
	const follow = (text: string) => { reading = text; painted.length = 0; };
	const painted: number[] = [];
	let laidOut = '';
	const size = () => [screen.top, screen.header, screen.height, screen.width, screen.contentWidth, view.contentHeight].join();
	laidOut = size();
	/** Runs one frame; `layout` changes the page (a header growing) after the frame's callbacks, as a CSS transition does. */
	const frame = async (layout?: () => void) => {
		if (screen.offset > max()) {
			screen.offset = max();
			scrolled = true;
		}
		if (scrolled) {
			scrolled = false;
			scroller.dispatchEvent(new Event('scroll'));
		}
		const callbacks = queued;
		queued = [];
		for (const callback of callbacks) {
			callback(performance.now());
			await flush();
		}
		layout?.();
		if (screen.offset > max()) {
			screen.offset = max();
			scrolled = true;
		}
		if (size() !== laidOut) {
			laidOut = size();
			for (const observer of [...observers]) observer.callback();
		}
		if (reading) painted.push(onScreen(reading));
	};
	/** The reader scrolls to `offset` and reads the line at the scroller's top edge from then on. */
	const readAt = async (offset: number) => {
		scroller.scrollTop = offset;
		await frame();
		await frame();
		reading = view.state.doc.lineAt(view.lineBlockAtHeight(edge() - view.documentTop).from).text;
		painted.length = 0;
		return onScreen(reading);
	};
	return { view, scroller, screen, frameEl, observers, painted, frame, readAt, follow, onScreen, max, stop, read: () => reading };
}

/** Painted tops further than `px` from `top`. */
const off = (painted: number[], top: number, px = 1) => painted.filter((at) => Math.abs(at - top) > px);

describe('keepPlaceWhenEditorMoves', () => {
	it('holds the selected place when the text column narrows before a layout scroll', async () => {
		const page = pane();
		await page.readAt(1000);
		const selected = captureDocumentPlace(page.view);
		holdPlace(page.view, selected, true);
		page.screen.contentWidth = 700;
		page.scroller.scrollTop += 120;
		page.scroller.dispatchEvent(new Event('scroll'));
		expect(heldPlace(page.view)?.from).toBe(selected.from);
		expect(page.scroller.scrollTop).toBe(selected.scrollTop);
		page.stop();
	});

	it('consumes the selecting press but lets a later wheel take over', async () => {
		const page = pane();
		await page.readAt(1000);
		page.scroller.dispatchEvent(new Event('pointerdown'));
		const selected = captureDocumentPlace(page.view);
		holdPlace(page.view, selected, true);
		page.screen.width = 700;
		page.scroller.scrollTop += 120;
		page.scroller.dispatchEvent(new Event('scroll'));
		expect(heldPlace(page.view)?.from).toBe(selected.from);
		expect(page.scroller.scrollTop).toBe(selected.scrollTop);
		await page.frame();
		page.scroller.dispatchEvent(new Event('wheel'));
		page.scroller.scrollTop += 120;
		page.scroller.dispatchEvent(new Event('scroll'));
		expect(heldPlace(page.view)?.from).not.toBe(selected.from);
		page.stop();
	});

	it('anchors after a clipped paragraph when that paragraph can rewrap above the first whole line', async () => {
		const page = pane();
		await page.readAt(1000);
		const block = page.view.lineBlockAtHeight(page.screen.header - page.view.documentTop);
		const anchor = placeAnchorAt(page.view, page.screen.header, page.screen.height);
		expect(anchor.from).toBe(page.view.lineBlockAt(block.to + 1).from);
		page.stop();
	});

	it('holds the reader\'s line on screen while the review bar eases open mid-document', async () => {
		const page = pane();
		const top = await page.readAt(2000);
		for (let step = 0; step < 10; step++) await page.frame(() => { page.screen.header += 10.4; });
		await page.frame();
		expect(page.painted).toHaveLength(11);
		expect(off(page.painted, top)).toEqual([]);
		page.stop();
	});

	it('holds it while a settling notice comes and goes', async () => {
		const page = pane();
		const top = await page.readAt(1500);
		await page.frame(() => { page.screen.header += 30; });
		await page.frame();
		await page.frame(() => { page.screen.header -= 30; });
		await page.frame();
		expect(off(page.painted, top)).toEqual([]);
		page.stop();
	});

	it('holds it while a status banner above the pane comes and goes, with the header growing under it', async () => {
		const page = pane();
		const top = await page.readAt(1500);
		await page.frame(() => { page.screen.top += 31.5; });
		await page.frame(() => { page.screen.header += 20; });
		await page.frame();
		await page.frame(() => { page.screen.top -= 31.5; });
		await page.frame(() => { page.screen.header -= 20; });
		await page.frame();
		expect(page.painted).toHaveLength(6);
		expect(off(page.painted, top)).toEqual([]);
		page.stop();
	});

	it('leaves a scroll of the page around the pane to the page: the text moves with the pane, never against it', async () => {
		const page = pane();
		const top = await page.readAt(1500);
		const offset = page.scroller.scrollTop;
		// A phone keyboard opening scrolls the page to show the caret, and the scroller shrinks under it.
		await page.frame(() => { page.screen.page += 120; page.screen.height -= 120; });
		await page.frame();
		expect(off(page.painted, top - 120)).toEqual([]);
		expect(page.scroller.scrollTop).toBe(offset);
		page.stop();
	});

	it('keeps a place taken under the banner where the reader had it once the banner goes', async () => {
		const page = pane();
		await page.frame(() => { page.screen.top += 31.5; });
		const top = await page.readAt(1500);
		await page.frame(() => { page.screen.top -= 31.5; });
		await page.frame();
		expect(off(page.painted, top)).toEqual([]);
		page.stop();
	});

	it('leaves a reader at the very start there, so the title stays in view under a review bar that arrives late', async () => {
		const page = pane();
		const title = await page.readAt(0);
		await page.frame(() => { page.screen.header += 104; });
		await page.frame();
		expect(page.scroller.scrollTop).toBe(0);
		expect(page.painted.at(-1)).toBe(title + 104);
		page.stop();
	});

	/** Puts the cursor, or a selection from the start of the text, on the line reading `Line n`, which starts `at` px down the text. */
	function inText(page: ReturnType<typeof pane>, n: number, { at, focused = true, selected = false }: { at: number; focused?: boolean; selected?: boolean }) {
		const line = [...page.view.contentDOM.querySelectorAll('.cm-line')].find((el) => el.textContent === `Line ${n}`)!;
		const text = document.createTreeWalker(line, NodeFilter.SHOW_TEXT).nextNode()!;
		if (focused) page.view.contentDOM.focus();
		const selection = document.getSelection()!;
		if (selected) selection.setBaseAndExtent(page.view.contentDOM.querySelector('.cm-line')!, 0, text, 3);
		else selection.collapse(text, 3);
		Range.prototype.getClientRects = () => [{ top: page.scroller.getBoundingClientRect().top - page.scroller.scrollTop + at }] as unknown as DOMRectList;
	}

	for (const selected of [false, true]) {
		it(`keeps the text still at the very start while a notice comes and goes over someone ${selected ? 'selecting' : 'typing'}, and is the start again after`, async () => {
			const page = pane();
			const title = await page.readAt(0);
			inText(page, 10, { at: 200, focused: !selected, selected });
			for (let round = 0; round < 2; round++) {
				await page.frame(() => { page.screen.top += 70; });
				await page.frame();
				expect(page.scroller.scrollTop).toBe(70);
				await page.frame(() => { page.screen.top -= 70; });
				await page.frame();
				expect(page.scroller.scrollTop).toBe(0);
			}
			expect(off(page.painted, title)).toEqual([]);
			await page.frame(() => { page.screen.header += 104; });
			await page.frame();
			expect(page.scroller.scrollTop).toBe(0);
			expect(page.painted.at(-1)).toBe(title + 104);
			page.stop();
		});
	}

	it('holds from where the start is on screen when the review bar grew before the notice', async () => {
		const page = pane();
		const title = await page.readAt(0);
		inText(page, 10, { at: 200 });
		await page.frame(() => { page.screen.header += 104; });
		await page.frame();
		await page.frame(() => { page.screen.top += 70; });
		await page.frame();
		expect(page.painted.at(-1)).toBe(title + 104);
		page.stop();
	});

	it('keeps a text that fits its pane still too, through a second, taller notice, and leaves it nothing to scroll after', async () => {
		const page = pane({ lines: 6 });
		const title = await page.readAt(0);
		inText(page, 5, { at: 200 });
		for (const step of [46, 24, -24, -46]) {
			await page.frame(() => { page.screen.top += step; });
			await page.frame();
		}
		expect(off(page.painted, title)).toEqual([]);
		expect(page.scroller.scrollHeight).toBe(page.scroller.clientHeight);
		page.stop();
	});

	it('never puts the line being typed in under the edge: a cursor near the start holds only as much as leaves it in view', async () => {
		const page = pane();
		const title = await page.readAt(0);
		inText(page, 1, { at: 24 });
		await page.frame(() => { page.screen.top += 70; });
		await page.frame();
		expect(page.scroller.scrollTop).toBe(24);
		await page.frame(() => { page.screen.top -= 70; });
		await page.frame();
		expect(page.scroller.scrollTop).toBe(0);
		expect(page.painted.at(-1)).toBe(title);
		page.stop();
	});

	it('moves the title with the notice for someone at the very start who is not in the text', async () => {
		const page = pane();
		const title = await page.readAt(0);
		inText(page, 10, { at: 200, focused: false });
		page.view.contentDOM.blur();
		await page.frame(() => { page.screen.top += 70; });
		await page.frame();
		expect(page.scroller.scrollTop).toBe(0);
		expect(page.painted.at(-1)).toBe(title + 70);
		page.stop();
	});

	for (const fromEnd of [0, 40, 200]) {
		for (const when of ['in a frame', 'in a task']) {
			it(`holds a reader ${fromEnd} px from the end when the header grows and shrinks ${when}, with the browser clamping the offset`, async () => {
				const page = pane({ header: 157 });
				const top = await page.readAt(page.max() - fromEnd);
				const change = async (px: number) => {
					if (when === 'in a frame') return page.frame(() => { page.screen.header += px; });
					page.screen.header += px;
					await page.frame();
				};
				await change(-108);
				await page.frame();
				await change(108);
				await page.frame();
				await change(-108);
				await page.frame();
				expect(off(page.painted, top)).toEqual([]);
				page.stop();
			});
		}
	}

	it('takes the place from the reader\'s own scroll at the new width', async () => {
		const page = pane();
		await page.readAt(2000);
		await page.frame(() => { page.screen.width = 500; });
		page.scroller.dispatchEvent(new Event('wheel'));
		page.scroller.scrollTop += 300;
		await page.frame();
		const line = page.view.state.doc.lineAt(page.view.lineBlockAtHeight(page.screen.header - page.view.documentTop).from).text;
		const top = page.onScreen(line);
		page.follow(line);
		await page.frame(() => { page.screen.header += 20; });
		await page.frame();
		expect(page.scroller.scrollTop).toBe(2320);
		expect(off(page.painted, top)).toEqual([]);
		page.stop();
	});

	// A keyboard reader on a margin card: Space or Page Down scrolls the scroller natively, with no editor transaction.
	it('takes the place from a key pressed on a card inside the scroller at the new width', async () => {
		const page = pane();
		await page.readAt(2000);
		await page.frame(() => { page.screen.width = 500; });
		const card = document.createElement('button');
		page.scroller.appendChild(card);
		card.dispatchEvent(new KeyboardEvent('keydown', { key: 'PageDown', bubbles: true }));
		page.scroller.scrollTop += 300;
		await page.frame();
		expect(page.scroller.scrollTop).toBe(2300);
		await page.frame(() => { page.screen.header += 20; });
		await page.frame();
		expect(page.scroller.scrollTop).toBe(2320);
		card.remove();
		page.stop();
	});

	// A key pressed before the text rewraps is not a scroll by hand at the new width: a scroll the next width change brings,
	// seen before that change's resize observation, is still laid back.
	it('still lays the place again over a key pressed before the width changes', async () => {
		const page = pane();
		const top = await page.readAt(2000);
		page.scroller.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
		await page.frame(() => { page.screen.width = 500; });
		page.screen.width = 450;
		page.scroller.scrollTop += 37;
		await page.frame();
		await page.frame();
		expect(off(page.painted, top)).toEqual([]);
		page.stop();
	});

	// A panel opened and closed again, with a scroll with no input while it was open: the place taken from that scroll holds
	// through the rewrap back, and the width it is then held at is the one it came back to.
	it('holds the place through a rewrap back to the first width, and takes a scroll with no input there', async () => {
		const page = pane();
		await page.readAt(2000);
		await page.frame(() => { page.screen.width = 500; });
		page.scroller.scrollTop += 300;
		await page.frame();
		expect(page.scroller.scrollTop).toBe(2300);
		const line = page.view.state.doc.lineAt(page.view.lineBlockAtHeight(page.screen.header - page.view.documentTop).from).text;
		const top = page.onScreen(line);
		page.follow(line);
		await page.frame(() => { page.screen.width = 800; });
		await page.frame();
		expect(off(page.painted, top)).toEqual([]);
		const back = page.scroller.scrollTop;
		page.scroller.scrollTop += 300;
		await page.frame();
		expect(page.scroller.scrollTop).toBe(back + 300);
		page.stop();
	});

	// The browser's find bar or a screen reader moves the document with no input on the page.
	it('takes a scroll with no input as the reader\'s place once the rewrap at the new width is laid', async () => {
		const page = pane();
		await page.readAt(2000);
		await page.frame(() => { page.screen.width = 500; });
		page.scroller.scrollTop += 300;
		await page.frame();
		expect(page.scroller.scrollTop).toBe(2300);
		const line = page.view.state.doc.lineAt(page.view.lineBlockAtHeight(page.screen.header - page.view.documentTop).from).text;
		const top = page.onScreen(line);
		page.follow(line);
		await page.frame(() => { page.screen.header += 20; });
		await page.frame();
		expect(page.scroller.scrollTop).toBe(2320);
		expect(off(page.painted, top)).toEqual([]);
		page.stop();
	});

	// A jump to a comment can start while a panel is still sliding: it lets go of the place, scrolls, and the place is taken
	// from where it lands.
	it('keeps where a jump lands while the width is still changing, and takes a later scroll with no input at the new width', async () => {
		const page = pane();
		await page.readAt(2000);
		await page.frame(() => { page.screen.width = 700; });
		releasePlace(page.view);
		page.scroller.scrollTop = 4000;
		await page.frame();
		await page.frame(() => { page.screen.width = 600; });
		await page.frame(() => { page.screen.width = 500; });
		expect(page.scroller.scrollTop).toBe(4000);
		page.scroller.scrollTop += 300;
		await page.frame();
		expect(page.scroller.scrollTop).toBe(4300);
		page.stop();
	});

	it('observes the scroller and its text through one resize observation', () => {
		const page = pane();
		// CodeMirror observes the scroller too, for its own measuring; only this module observes the text.
		const ours = () => page.observers.filter((observer) => observer.targets.includes(page.view.contentDOM));
		expect(ours().map((observer) => observer.targets)).toEqual([[page.scroller, page.view.contentDOM]]);
		page.stop();
		expect(ours()).toEqual([]);
	});

	it('takes a scroll of the reader\'s as their place, never its own', async () => {
		const page = pane();
		await page.readAt(1000);
		const top = await page.readAt(3000);
		await page.frame(() => { page.screen.header += 60; });
		await page.frame();
		expect(off(page.painted, top)).toEqual([]);
		page.stop();
	});
});

describe('dispatchKeepingPlace', () => {
	it('holds the reader\'s line through a 30-piece streamed write above it, without creeping', async () => {
		const page = pane();
		const top = await page.readAt(2000);
		for (let piece = 0; piece < 30; piece++) {
			page.view.dispatch({ changes: { from: 0, insert: `Streamed ${piece}\n` } });
			await page.frame();
		}
		expect(page.painted).toHaveLength(30);
		expect(off(page.painted, top)).toEqual([]);
		page.stop();
	});

	it('takes the scroll CodeMirror makes to keep its own anchor through a streamed write as the editor\'s, never the reader\'s', async () => {
		const page = pane();
		const top = await page.readAt(2000);
		for (let piece = 0; piece < 30; piece++) {
			// CodeMirror moves the offset by the height the write added above its anchor, inside the write's measure; the
			// browser keeps whole pixels, so it lands a pixel short. Its scroll event fires in the next frame, before paint.
			page.view.requestMeasure({ read: () => null, write: () => { page.scroller.scrollTop += page.view.defaultLineHeight - 1; } });
			page.view.dispatch({ changes: { from: 0, insert: `Streamed ${piece}\n` } });
			await page.frame();
		}
		expect(page.painted).toHaveLength(30);
		expect(off(page.painted, top)).toEqual([]);
		page.stop();
	});

	it('lays the place for the frame that paints, not for a notice shown and gone inside the dispatching task', async () => {
		const page = pane();
		const top = await page.readAt(2000);
		// The settling notice is in the header while the write is applied and leaves before the frame: no frame paints it,
		// and no resize observation reports it. The write leaves the text's height as it was (live typing reveals its text
		// over later frames), so nothing else is observed either.
		page.screen.header += 108;
		page.view.dispatch({ changes: { from: 0, to: 4, insert: 'Lane' } });
		page.screen.header -= 108;
		await page.frame();
		await page.frame();
		expect(page.painted).toHaveLength(2);
		expect(off(page.painted, top)).toEqual([]);
		page.stop();
	});

	it('holds a near-bottom reader in place, never following, for remote edits that are not appends', async () => {
		const page = pane();
		const top = await page.readAt(page.max() - 10);
		for (const change of [
			(end: number) => ({ from: end - 1, insert: '\n' }),
			() => ({ from: 0, insert: 'zero\n' }),
			(end: number) => ({ from: end - 2, to: end }),
		]) {
			page.view.dispatch({ changes: change(page.view.state.doc.length) });
			await page.frame();
		}
		expect(off(page.painted, top)).toEqual([]);
		page.stop();
	});

	it('follows text another writer appends when the reader is within the near-bottom distance of the end', async () => {
		const page = pane();
		await page.readAt(page.max() - (NEAR_BOTTOM_PX - 1));
		page.view.dispatch({ changes: { from: page.view.state.doc.length, insert: '\nfour\nfive' } });
		await page.frame();
		expect(page.scroller.scrollTop).toBe(page.max());
		page.view.dispatch({ changes: { from: page.view.state.doc.length, insert: '\nsix' } });
		await page.frame(() => { page.screen.header += 40; });
		expect(page.scroller.scrollTop).toBe(page.max());
		page.stop();
	});

	it('keeps the place of a reader at or beyond the near-bottom distance when text is appended', async () => {
		const page = pane();
		const top = await page.readAt(page.max() - NEAR_BOTTOM_PX);
		page.view.dispatch({ changes: { from: page.view.state.doc.length, insert: '\nfour' } });
		await page.frame();
		expect(off(page.painted, top)).toEqual([]);
		page.stop();
	});

	it('follows a near-bottom reader when a batch carries an append alongside an edit higher up', async () => {
		const page = pane();
		await page.readAt(page.max() - 10);
		const above = page.view.state.update({ changes: { from: 0, insert: 'zero\n' } });
		const append = above.state.update({ changes: { from: above.state.doc.length, insert: '\nfour' } });
		page.view.dispatch([above, append]);
		await page.frame();
		expect(page.scroller.scrollTop).toBe(page.max());
		page.stop();
	});

	it('lets the editor scroll to the caret or a comment, and holds wherever that lands', async () => {
		const page = pane();
		await page.readAt(1000);
		// CodeMirror scrolls inside its next measure; this model has no layout for it to read, so the write is made there by hand.
		page.view.requestMeasure({ read: () => null, write: () => { page.scroller.scrollTop = 4000; } });
		page.view.dispatch({ effects: EditorView.scrollIntoView(page.view.state.doc.line(300).from, { y: 'start' }) });
		// A notice opens in the same frame: the resize observation comes before the scroll's event. The jump stands, and the
		// text it landed on holds still under the notice.
		await page.frame(() => { page.screen.header += 50; });
		expect(page.scroller.scrollTop).toBe(4050);
		const landed = page.view.state.doc.lineAt(captureDocumentPlace(page.view).from).text;
		page.follow(landed);
		const top = page.onScreen(landed);
		await page.frame(() => { page.screen.header -= 50; });
		await page.frame();
		expect(page.scroller.scrollTop).toBe(4000);
		expect(off(page.painted, top)).toEqual([]);
		page.stop();
	});
});

describe('dispatchKeepingPlace timing', () => {
	// No frame ever runs, so a measure pass that runs now is seen as the waiting frame being cancelled (CodeMirror's
	// measure cancels it before measuring).
	const FRAME = 7;
	let cancelFrame: ReturnType<typeof vi.fn>;
	beforeEach(() => {
		cancelFrame = vi.fn();
		vi.stubGlobal('requestAnimationFrame', () => FRAME);
		vi.stubGlobal('cancelAnimationFrame', cancelFrame);
	});

	/** An editor with a measure pass waiting for the next frame; `measured` reports whether it has run since. */
	function waiting() {
		const view = new EditorView({ doc: 'one\ntwo\nthree', parent: root, dispatchTransactions: dispatchKeepingPlace });
		view.requestMeasure();
		cancelFrame.mockClear();
		return { view, measured: () => cancelFrame.mock.calls.some(([id]) => id === FRAME) };
	}

	it('lays out a change the reader did not make before any other update can follow it', () => {
		const { view, measured } = waiting();
		view.dispatch({ changes: { from: 0, to: 4 } });
		expect(measured()).toBe(true);
		view.destroy();
	});

	it("leaves the reader's own typing and any update that changes no text to the next frame", () => {
		const { view, measured } = waiting();
		view.dispatch({ changes: { from: 0, insert: 'x' }, userEvent: 'input.type' });
		view.dispatch({ selection: { anchor: 2 } });
		expect(view.state.doc.toString()).toBe('xone\ntwo\nthree');
		expect(measured()).toBe(false);
		view.destroy();
	});
});

describe('restoreDocumentPlace', () => {
	/** Runs frames until the restore ends; returns how many ran. `layout` may change the page in a given frame. */
	async function run(page: ReturnType<typeof pane>, pending: Promise<void>, layout: (frame: number) => void = () => {}) {
		let done = false;
		void pending.then(() => { done = true; });
		await flush();
		let frames = 0;
		while (!done && frames < 400) await page.frame(() => layout(frames++));
		expect(done).toBe(true);
		return frames;
	}

	/** The reader leaves a place at `offset` for the start; the place then comes back while they read `line`. */
	async function leftAt(page: ReturnType<typeof pane>, offset: number) {
		const top = await page.readAt(offset);
		const line = page.read();
		const place = captureDocumentPlace(page.view);
		await page.readAt(0);
		page.follow(line);
		return { top, place };
	}

	it('holds the line on screen when the header grows during a tab return (the review bar or a notice at frame 2)', async () => {
		const page = pane();
		const { top, place } = await leftAt(page, 3000);
		const placed: number[] = [];
		const pending = restoreDocumentPlace(root, place, { mode: 'tab-return', onPlaced: () => placed.push(page.onScreen(page.read())) });
		const frames = await run(page, pending, (frame) => { if (frame === 2) page.screen.header += 40; });
		expect(frames).toBeGreaterThan(3);
		expect(placed).toEqual([top]);
		expect(page.painted).toHaveLength(frames);
		expect(off(page.painted, top)).toEqual([]);
		page.stop();
	});

	it('holds an image on screen when the header grows during its Back', async () => {
		const page = pane({ image: 220 });
		const line = page.view.state.doc.line(221);
		await page.readAt(page.view.lineBlockAt(line.from).top - 90);
		const top = page.onScreen(IMAGE);
		const request = { src: '/api/files/content?path=shots%2Fscreen.png', alt: 'Mock screen', from: line.from, to: line.to, scrollTop: page.scroller.scrollTop, top };
		await page.readAt(0);
		page.follow(IMAGE);
		const frames = await run(page, restoreDocumentPlace(root, request), (frame) => { if (frame === 2) page.screen.header += 40; });
		expect(page.painted).toHaveLength(frames);
		expect(off(page.painted, top)).toEqual([]);
		page.stop();
	});

	it('falls back to the line that was at the top at the saved offset when an edit moved the image', async () => {
		const page = pane({ image: 220 });
		const line = page.view.state.doc.line(221);
		const at = page.view.lineBlockAt(line.from).top - 90;
		const top = await page.readAt(at);
		const reading = page.read();
		const request = { src: 'x', alt: 'Mock screen', from: line.from + 3, to: line.to + 3, scrollTop: at, top: 0 };
		await page.readAt(0);
		page.follow(reading);
		await run(page, restoreDocumentPlace(root, request));
		expect(page.scroller.scrollTop).toBe(at);
		expect(off(page.painted, top)).toEqual([]);
		page.stop();
	});

	it('does nothing when the document is not on screen', async () => {
		await expect(restoreDocumentPlace(undefined, { from: 0, top: 0, scrollTop: 300 })).resolves.toBeUndefined();
		await expect(restoreDocumentPlace(root, { from: 0, top: 0, scrollTop: 300 })).resolves.toBeUndefined();
	});

	it('finishes the real restore when no editor exists', async () => {
		const finished = vi.fn();
		const restorer = documentRestorer(() => root);
		restorer.restore({ from: 0, top: 0, scrollTop: 300 }, { mode: 'tab-return' }, finished);
		await vi.waitFor(() => expect(finished).toHaveBeenCalledOnce());
		restorer.abort();
	});

	it('reports actual placement before waiting for frames', async () => {
		const page = pane();
		const { place } = await leftAt(page, 3000);
		const placed = vi.fn();
		const restorer = documentRestorer(() => root);
		restorer.restore(place, { mode: 'tab-return', onPlaced: placed });
		await vi.waitFor(() => expect(placed).toHaveBeenCalledOnce());
		restorer.abort();
		page.stop();
	});

	it('ends when the reader scrolls, and never moves the document back over them', async () => {
		const page = pane();
		const { place } = await leftAt(page, 3000);
		const pending = restoreDocumentPlace(root, place, { mode: 'back' });
		await flush();
		await page.frame();
		page.scroller.scrollTop = 5000;
		const frames = await run(page, pending);
		expect(frames).toBeLessThan(3);
		await page.frame(() => { page.screen.header += 40; });
		expect(page.scroller.scrollTop).toBe(5040);
		page.stop();
	});

	it('stops a superseded restore before it touches the document', async () => {
		const page = pane();
		const { place } = await leftAt(page, 3000);
		const controller = new AbortController();
		const placed = vi.fn();
		const pending = restoreDocumentPlace(root, place, { mode: 'tab-return', signal: controller.signal, onPlaced: placed });
		controller.abort();
		await run(page, pending);
		expect(page.scroller.scrollTop).toBe(0);
		expect(placed).not.toHaveBeenCalled();
		page.stop();
	});
});

/** The source with its comments taken out, so prose about a write is not counted as one. */
const code = (source: string) => source.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/.*$/gm, '');

describe('one place, one writer', () => {
	const both = code(readingSource) + code(imageSource);

	it('writes the scroll offset in exactly one place, applyPlace', () => {
		expect(both.match(/\.scrollTop\s*[-+]?=(?!=)/g)).toHaveLength(1);
		const applyPlace = /export function applyPlace[\s\S]*?\n}\n/.exec(code(readingSource))![0];
		expect(applyPlace).toMatch(/\.scrollTop\s*=(?!=)/);
	});

	it('leaves the margin column\'s hold to the keeper: it sets the place and writes no offset of its own', () => {
		expect(code(marginSource).match(/\.scrollTop\s*[-+]?=(?!=)/g)).toBeNull();
		expect(code(marginSource)).toMatch(/holdPlace\(/);
	});

	it('has one place type and one way to read a place', () => {
		expect(both.match(/interface \w*Place\b/g)).toEqual(['interface TextDocumentPlace']);
		expect(both.match(/function capture\w*/g)).toEqual(['function captureDocumentPlace']);
	});

	it('makes one resize observation per document scroller', () => {
		expect(both.match(/new ResizeObserver/g)).toHaveLength(1);
	});
});
