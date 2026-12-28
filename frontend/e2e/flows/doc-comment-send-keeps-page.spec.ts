import { test } from '../support/test';
import { expect, type Page } from '@playwright/test';
import { openLiveDocument, seedLiveDocument } from '../support/liveDocument';
import { enterDocumentEdit } from '../support/documentReading';
import { longPressThenSelect } from '../support/tableCells';
import { setDebugVersionOverlay } from '../support/heldComments';

/**
 * Sending a comment leaves the page where the reader has it: on a word low in a table cell taller than the window, on a line the
 * pane's edge cuts, late in a paragraph that starts above the view, after the reader scrolled away from the text while writing, and
 * after a long comment. So does sending a reply from a phone's sheet.
 */
const filler = (label: string) => Array.from({ length: 24 }, (_, i) => `Paragraph ${label}${i} with ordinary text in it.`).join('\n\n');
const tallCell = Array.from({ length: 180 }, (_, i) => `word${i} and some more`).join(' ');
const tallText = Array.from({ length: 180 }, (_, i) => `part${i} of the text`).join(' ');
const DOC = [
	'# Send keeps the page', '', filler('a'), '', 'A line with proseword to comment on.', '', filler('b'), '',
	`${tallText} paraword end.`, '', filler('d'), '',
	'| Item | Notes |', '| --- | --- |', `| tall | ${tallCell} cellword end |`, '', filler('c'),
].join('\n');

const LONG_NOTE = Array.from({ length: 30 }, (_, i) => `Line ${i} of a long comment.`).join('\n');

/** `at` is how far down the pane the word is when it is selected; `to`, where the reader scrolls it before Send (outside 0 to 1 is out of view). */
const CASES: { name: string; word: string; at: number; to: number; width: 1440 | 393; note?: string }[] = [
	{ name: 'low in a tall table cell', word: 'cellword', at: 0.3, to: 0.3, width: 1440 },
	{ name: 'low in a tall table cell, scrolled while writing', word: 'cellword', at: 0.5, to: 0.1, width: 393 },
	...([1440, 393] as const).flatMap((width) => [
		{ name: 'late in a paragraph that starts above the view', word: 'paraword', at: 0.3, to: 0.3, width },
		{ name: 'the line cut by the top edge', word: 'proseword', at: 0.4, to: 0, width },
		{ name: 'the line cut by the bottom edge', word: 'proseword', at: 0.4, to: 1, width },
	]),
	{ name: 'the reader scrolled past', word: 'proseword', at: 0.4, to: -0.2, width: 393 },
	{ name: 'the reader scrolled back above', word: 'proseword', at: 0.4, to: 1.2, width: 393 },
	{ name: 'after a long comment', word: 'proseword', at: 0.3, to: 0.3, width: 393, note: LONG_NOTE },
];

const canvasScroller = async (page: Page) => (await page.locator('.cm-scroller').evaluateHandle((node) => {
	for (let element: HTMLElement | null = node as HTMLElement; element; element = element.parentElement) {
		if (/auto|scroll/.test(getComputedStyle(element).overflowY) && element.scrollHeight > element.clientHeight) return element;
	}
	throw new Error('the document has no scrolling viewport');
})).asElement()!;

/** The middle of `word` on screen, and how far down the pane that is (0 its top, 1 its bottom); null while its line is not drawn. */
const placeOf = async (page: Page, word: string) => (await canvasScroller(page)).evaluate((pane, word) => {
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
async function scrollWordTo(page: Page, word: string, down: number) {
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

/** The most the page moves from `from`. A jump starts within a few frames and corrects itself for up to a few more: this watches well past that. */
const farthestMove = async (page: Page, from: number) => (await canvasScroller(page)).evaluate((element, from) => new Promise<number>((done) => {
	let moved = 0, frames = 0;
	const look = () => {
		moved = Math.max(moved, Math.abs(element.scrollTop - from));
		if ((frames += 1) < 60) requestAnimationFrame(look); else done(moved);
	};
	look();
}), from);

for (const { name, word, at, to, width, note = 'A note.' } of CASES) {
	const phone = width === 393;
	test(`sending a comment leaves the page where it is: ${name}, at ${width}`, async ({ page, request }, info) => {
		test.skip(info.project.name !== (phone ? 'chromium-mobile' : 'chromium-desktop'));
		test.setTimeout(90_000);
		await page.setViewportSize({ width, height: phone ? 852 : 900 });
		await setDebugVersionOverlay(request, false);
		await openLiveDocument(page, await seedLiveDocument(request, `send-keeps-${width}`, DOC), 'Paragraph a0 with ordinary text in it.');
		const cell = word === 'cellword';
		if (phone && cell) await enterDocumentEdit(page);
		await scrollWordTo(page, word, at);
		const spot = (await placeOf(page, word))!;
		if (phone && cell) {
			await page.touchscreen.tap(spot.x, spot.y);
			const editor = page.locator('.cm-md-cell-editor .cm-content');
			await expect(editor).toBeFocused();
			await longPressThenSelect(editor, word);
		} else await page.mouse.dblclick(spot.x, spot.y);
		await page.locator('.sel-comment').click();
		const field = page.getByPlaceholder('Comment, or @ to tag an agent');
		await field.fill(note);
		if (to !== at) await scrollWordTo(page, word, to);

		const pane = await canvasScroller(page);
		const before = await pane.evaluate((element) => element.scrollTop);
		await page.locator('.composer').getByRole('button', { name: 'Comment', exact: true }).click();
		await expect(field).toHaveCount(0);
		await expect(page.getByPlaceholder('Reply…')).toBeVisible();
		const farthest = await farthestMove(page, before);
		await page.screenshot({ path: info.outputPath(`sent-${width}.png`), animations: 'disabled' });
		expect(farthest, 'pixels the page moved after Send').toBeLessThanOrEqual(1);
	});
}

/** In a thread opened by tapping its text. The sheet resizes as the reply joins the thread; at 320 the short reply's sheet ends up over the text. */
const REPLIES = [
	{ size: { width: 393, height: 852 }, at: 0.25, reply: 'long' },
	{ size: { width: 320, height: 640 }, at: 0.6, reply: 'short' },
	{ size: { width: 320, height: 640 }, at: 0.6, reply: 'long' },
] as const;

for (const { size, at, reply: length } of REPLIES) {
	test(`sending a ${length} reply leaves the page where it is, at ${size.width}`, async ({ page, request }, info) => {
		test.skip(info.project.name !== 'chromium-mobile');
		test.setTimeout(90_000);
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
		await field.fill(length === 'long' ? Array.from({ length: 12 }, (_, i) => `Reply line ${i}`).join('\n') : 'A reply.');
		// The sheet grows with the field and may lift the page while the reader writes: Send is judged from where that ends.
		const pane = await canvasScroller(page);
		let before = -1;
		await expect.poll(async () => {
			const last = before;
			before = await pane.evaluate((element) => element.scrollTop);
			return before === last;
		}, { intervals: [400] }).toBe(true);
		await page.getByRole('button', { name: 'Send reply' }).click();
		await expect(field).toHaveValue('');
		const farthest = await farthestMove(page, before);
		await page.screenshot({ path: info.outputPath(`replied-${size.width}-${length}.png`), animations: 'disabled' });
		expect(farthest, 'pixels the page moved after Send').toBeLessThanOrEqual(1);
	});
}
