import type { APIRequestContext, Locator, Page } from '@playwright/test';
import { expect } from '@playwright/test';
import { openLiveDocument, seedLiveDocument } from './liveDocument';
import { setDebugVersionOverlay } from './heldComments';

/** A long document with one word to comment on in each kind of place, and what reads or moves where that word is on screen. */
const filler = (label: string) => Array.from({ length: 24 }, (_, i) => `Paragraph ${label}${i} with ordinary text in it.`).join('\n\n');
const tallCell = Array.from({ length: 180 }, (_, i) => `word${i} and some more`).join(' ');
const tallText = Array.from({ length: 180 }, (_, i) => `part${i} of the text`).join(' ');
export const DOC = [
	'# Send keeps the page', '', filler('a'), '', 'A line with proseword to comment on.', '', filler('b'), '',
	`${tallText} paraword end.`, '', filler('d'), '',
	'| Item | Notes |', '| --- | --- |', `| tall | ${tallCell} cellword end |`, '', filler('c'),
].join('\n');

const canvasScroller = async (page: Page) => (await page.locator('.cm-scroller').evaluateHandle((node) => {
	for (let element: HTMLElement | null = node as HTMLElement; element; element = element.parentElement) {
		if (/auto|scroll/.test(getComputedStyle(element).overflowY) && element.scrollHeight > element.clientHeight) return element;
	}
	throw new Error('the document has no scrolling viewport');
})).asElement()!;

/** The middle of `word` on screen, and how far down the pane that is (0 its top, 1 its bottom); null while its line is not drawn. */
export const placeOf = async (page: Page, word: string) => (await canvasScroller(page)).evaluate((pane, word) => {
	const box = pane.getBoundingClientRect(), walk = document.createTreeWalker(pane.querySelector('.cm-content')!, NodeFilter.SHOW_TEXT);
	for (let node = walk.nextNode(); node; node = walk.nextNode()) {
		const index = node.textContent!.indexOf(word);
		if (index < 0) continue;
		const range = document.createRange();
		range.setStart(node, index); range.setEnd(node, index + word.length);
		const drawn = range.getBoundingClientRect();
		if (drawn.height) return { x: drawn.left + drawn.width / 2, y: drawn.top + drawn.height / 2, down: (drawn.top + drawn.height / 2 - box.top) / box.height };
	}
	return null;
}, word);

/**
 * Scrolls, as a reader does, until `word` is `down` of the way down the pane. Heights are estimates until drawn, so it repeats until the
 * word holds there. The wheel event is what tells the document a reader is scrolling: without it, the placement a comment box makes as it
 * opens is still being checked and takes the page back.
 */
export async function scrollWordTo(page: Page, word: string, down: number) {
	const pane = await canvasScroller(page);
	await expect(async () => {
		const place = await placeOf(page, word);
		await pane.evaluate((element, by) => {
			element.dispatchEvent(new WheelEvent('wheel', { bubbles: true }));
			element.scrollTop += by === null ? 300 : by * element.getBoundingClientRect().height;
		}, place && place.down - down);
		await page.evaluate(() => new Promise<void>((done) => requestAnimationFrame(() => requestAnimationFrame(() => done()))));
		expect(Math.abs(((await placeOf(page, word))?.down ?? 9) - down)).toBeLessThan(0.01);
	}).toPass({ timeout: 20_000, intervals: [0] });
}

/**
 * Watches where `word` is on screen from now, every frame, and returns what ends the watch: the farthest it got from where it started, in
 * pixels, after a second more of frames. Started before the press, so a jump that settles back while the answer is on its way counts.
 * In a frame where the word's line isn't drawn, how far the page has scrolled stands in for it.
 */
export async function watchWord(page: Page, word: string): Promise<() => Promise<number>> {
	const watch = await (await canvasScroller(page)).evaluateHandle((pane, word) => {
		const state = { farthest: 0, frames: 0, stop: false };
		let node: Text | null = null;
		const top = (): number | null => {
			if (!node?.isConnected || !node.data.includes(word)) {
				const walk = document.createTreeWalker(pane.querySelector('.cm-content')!, NodeFilter.SHOW_TEXT);
				do node = walk.nextNode() as Text | null; while (node && !node.data.includes(word));
			}
			if (!node) return null;
			const range = document.createRange(), index = node.data.indexOf(word);
			range.setStart(node, index); range.setEnd(node, index + word.length);
			const drawn = range.getBoundingClientRect();
			return drawn.height ? drawn.top : null;
		};
		const started = { top: top(), scroll: pane.scrollTop };
		const look = () => {
			const now = top();
			const moved = now !== null && started.top !== null ? now - started.top : pane.scrollTop - started.scroll;
			state.farthest = Math.max(state.farthest, Math.abs(moved));
			state.frames += 1;
			if (!state.stop) requestAnimationFrame(look);
		};
		look();
		return state;
	}, word);
	return () => watch.evaluate((state) => new Promise<number>((done) => {
		const until = state.frames + 60;
		const wait = () => { if (state.frames < until) requestAnimationFrame(wait); else { state.stop = true; done(state.farthest); } };
		wait();
	}));
}

/**
 * Comments on `proseword`, closes the sheet and opens the thread again by tapping its text; returns its Reply field, pressed. `proseword`
 * is `at` of the way down the pane when it is tapped.
 */
export async function openThread(page: Page, request: APIRequestContext, size: { width: number; height: number }, at: number): Promise<Locator> {
	await page.setViewportSize(size);
	await setDebugVersionOverlay(request, false);
	await openLiveDocument(page, await seedLiveDocument(request, `reply-keeps-${size.width}`, DOC), 'Paragraph a0 with ordinary text in it.');
	await scrollWordTo(page, 'proseword', at);
	const spot = (await placeOf(page, 'proseword'))!;
	await page.mouse.dblclick(spot.x, spot.y);
	await page.locator('.sel-comment').click();
	await page.getByPlaceholder('Comment, or @ to tag an agent').fill('A note.');
	await page.locator('.composer').getByRole('button', { name: 'Comment', exact: true }).click();
	const field = page.getByPlaceholder('Reply…');
	await expect(field).toBeVisible();
	await page.getByRole('button', { name: 'Close', exact: true }).first().click();
	await expect(field).toHaveCount(0);
	await scrollWordTo(page, 'proseword', at);
	const again = (await placeOf(page, 'proseword'))!;
	await page.touchscreen.tap(again.x, again.y);
	await field.click();
	return field;
}

/** The sheet grows with the field and may lift the page while the reader writes: Send is judged from where that ends. */
export async function pageAtRest(page: Page) {
	const pane = await canvasScroller(page);
	let before = -1;
	await expect.poll(async () => {
		const last = before;
		before = await pane.evaluate((element) => element.scrollTop);
		return before === last;
	}, { intervals: [400] }).toBe(true);
}

/** How far the word is above the sheet, in pixels (below 0: covered), and how much of the newest reply shows inside the sheet. */
export async function sheetRoom(page: Page) {
	const word = (await placeOf(page, 'proseword'))!;
	return page.locator('.drawer-panel').last().evaluate((panel, y) => {
		const reply = [...panel.querySelectorAll('.ct-reply')].at(-1)?.getBoundingClientRect(), body = panel.querySelector('.drawer-body')!.getBoundingClientRect();
		return { above: Math.round(panel.getBoundingClientRect().top - y), reply: reply ? Math.round(Math.min(reply.bottom, body.bottom) - Math.max(reply.top, body.top)) : 0 };
	}, word.y);
}
