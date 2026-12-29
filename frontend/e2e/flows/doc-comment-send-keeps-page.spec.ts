import { test } from '../support/test';
import { createThread, TEST_TOKEN } from '../support/corsia';
import { expect, type APIRequestContext, type Locator, type Page } from '@playwright/test';
import { openLiveDocument, seedLiveDocument } from '../support/liveDocument';
import { enterDocumentEdit } from '../support/documentReading';
import { longPressThenSelect } from '../support/tableCells';
import { setDebugVersionOverlay } from '../support/heldComments';

/**
 * Sending a comment leaves the page where the reader has it: on a word low in a table cell taller than the window, on a line the
 * pane's edge cuts, late in a paragraph that starts above the view, after the reader scrolled away from the text while writing, and
 * after a long comment. So does a reply from a phone's sheet, whenever it lands. The keyboard and the reader's own writing still lift
 * the text above the sheet.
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

/**
 * Watches where `word` is on screen from now, every frame, and returns what ends the watch: the farthest it got from where it started, in
 * pixels, after a second more of frames. Started before the press, so a jump that settles back while the answer is on its way counts.
 * In a frame where the word's line isn't drawn, how far the page has scrolled stands in for it.
 */
async function watchWord(page: Page, word: string): Promise<() => Promise<number>> {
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

		const farthestMove = await watchWord(page, word);
		await page.locator('.composer').getByRole('button', { name: 'Comment', exact: true }).click();
		await expect(field).toHaveCount(0);
		await expect(page.getByPlaceholder('Reply…')).toBeVisible();
		const farthest = await farthestMove();
		await page.screenshot({ path: info.outputPath(`sent-${width}.png`), animations: 'disabled' });
		expect(farthest, 'pixels the word moved from Send on').toBeLessThanOrEqual(1);
	});
}

/**
 * Comments on `proseword`, closes the sheet and opens the thread again by tapping its text; returns its Reply field, pressed. `proseword`
 * is `at` of the way down the pane when it is tapped.
 */
async function openThread(page: Page, request: APIRequestContext, size: { width: number; height: number }, at: number): Promise<Locator> {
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
async function pageAtRest(page: Page) {
	const pane = await canvasScroller(page);
	let before = -1;
	await expect.poll(async () => {
		const last = before;
		before = await pane.evaluate((element) => element.scrollTop);
		return before === last;
	}, { intervals: [400] }).toBe(true);
}

/** How far the word is above the sheet, in pixels (below 0: covered), and how much of the newest reply shows inside the sheet. */
async function sheetRoom(page: Page) {
	const word = (await placeOf(page, 'proseword'))!;
	return page.locator('.drawer-panel').last().evaluate((panel, y) => {
		const reply = [...panel.querySelectorAll('.ct-reply')].at(-1)?.getBoundingClientRect(), body = panel.querySelector('.drawer-body')!.getBoundingClientRect();
		return { above: Math.round(panel.getBoundingClientRect().top - y), reply: reply ? Math.round(Math.min(reply.bottom, body.bottom) - Math.max(reply.top, body.top)) : 0 };
	}, word.y);
}

const LONG_REPLY = Array.from({ length: 12 }, (_, i) => `Reply line ${i}`).join('\n');

/** The sheet resizes as the reply joins the thread; at 320 the short reply's sheet ends up over the text. */
const REPLIES = [
	{ size: { width: 393, height: 852 }, at: 0.25, reply: 'long' },
	{ size: { width: 320, height: 640 }, at: 0.6, reply: 'short' },
	{ size: { width: 320, height: 640 }, at: 0.6, reply: 'long' },
] as const;

for (const { size, at, reply: length } of REPLIES) {
	test(`sending a ${length} reply leaves the page where it is, at ${size.width}`, async ({ page, request }, info) => {
		test.skip(info.project.name !== 'chromium-mobile');
		test.setTimeout(90_000);
		const field = await openThread(page, request, size, at);
		await field.fill(length === 'long' ? LONG_REPLY : 'A reply.');
		await pageAtRest(page);
		const farthestMove = await watchWord(page, 'proseword');
		await page.getByRole('button', { name: 'Send reply' }).click();
		await expect(field).toHaveValue('');
		const farthest = await farthestMove();
		await page.screenshot({ path: info.outputPath(`replied-${size.width}-${length}.png`), animations: 'disabled' });
		const room = await sheetRoom(page);
		console.log(`ROOM ${size.width} ${length} ${JSON.stringify(room)}`);
		expect(farthest, 'pixels the word moved from Send on').toBeLessThanOrEqual(1);
		expect(room.above, 'pixels the word is above the sheet').toBeGreaterThan(0);
		expect(room.reply, 'pixels of the sent reply that show in the sheet').toBeGreaterThan(20);
	});
}

/** `slow`: the answer is held until the reader has typed on; `quick`: it comes at once, and the sheet is still settling as the reader types. */
for (const answer of ['slow', 'quick'] as const) {
	test(`a ${answer} answer to a reply, with the next one being typed, leaves the page where it is`, async ({ page, request }, info) => {
		test.skip(info.project.name !== 'chromium-mobile');
		test.setTimeout(90_000);
		const field = await openThread(page, request, { width: 393, height: 852 }, 0.25);
		let land = () => {}, posts = 0;
		const held = new Promise<void>((done) => { land = done; });
		// The address carries a query.
		await page.route('**/api/artifacts/*/comments*', async (route) => {
			if (route.request().method() === 'POST') { posts += 1; if (answer === 'slow') await held; }
			await route.continue();
		});
		await field.fill(LONG_REPLY);
		await pageAtRest(page);
		const farthestMove = await watchWord(page, 'proseword');
		await page.getByRole('button', { name: 'Send reply' }).click();
		await field.pressSequentially(' and', { delay: 30 });
		await expect(page.locator('.ct-reply')).toHaveCount(answer === 'slow' ? 0 : 1);
		land();
		await field.pressSequentially(' the next', { delay: 30 });
		await expect(page.locator('.ct-reply')).toHaveCount(1);
		expect(posts, 'replies that went through the held address').toBe(1);
		const farthest = await farthestMove();
		await page.screenshot({ path: info.outputPath(`typed-on-${answer}.png`), animations: 'disabled' });
		expect(farthest, 'pixels the word moved from Send on').toBeLessThanOrEqual(1);
	});
}

test('bringing the keyboard up again after a reply lifts the text back above the sheet', async ({ page, request }, info) => {
	test.skip(info.project.name !== 'chromium-mobile');
	test.setTimeout(90_000);
	const size = { width: 393, height: 852 };
	const field = await openThread(page, request, size, 0.25);
	await field.fill(LONG_REPLY);
	await pageAtRest(page);
	await page.getByRole('button', { name: 'Send reply' }).click();
	await expect(field).toHaveValue('');
	await expect(page.locator('.ct-reply')).toHaveCount(1);
	await pageAtRest(page);
	// The keyboard comes up over the lower part of the screen, with nothing typed.
	await page.setViewportSize({ ...size, height: 500 });
	await expect.poll(async () => {
		const sheet = (await page.locator('.drawer-panel').last().boundingBox())!, word = (await placeOf(page, 'proseword'))!;
		return Math.round(sheet.y - word.y);
	}, { message: 'pixels the word is above the sheet' }).toBeGreaterThan(0);
	await page.screenshot({ path: info.outputPath('keyboard-up.png'), animations: 'disabled' });
});

test('a reply that fails to post and goes later on its own leaves the page where it is', async ({ page, request }, info) => {
	test.skip(info.project.name !== 'chromium-mobile');
	test.setTimeout(90_000);
	const size = { width: 320, height: 640 };
	const field = await openThread(page, request, size, 0.6);
	let posts = 0;
	await page.route('**/api/artifacts/*/comments*', async (route) => {
		if (route.request().method() === 'POST' && (posts += 1) === 1) await route.abort();
		else await route.continue();
	});
	await field.fill(LONG_REPLY);
	await pageAtRest(page);
	await page.getByRole('button', { name: 'Send reply' }).click();
	await expect.poll(() => posts).toBe(1);
	await pageAtRest(page);
	await expect(page.locator('.ct-reply')).toHaveCount(0);
	// The reader brings the keyboard up and puts it away while the reply waits.
	for (const height of [440, size.height]) { await page.setViewportSize({ ...size, height }); await pageAtRest(page); }
	const farthestMove = await watchWord(page, 'proseword');
	// Coming back to the app is what sends a waiting reply.
	await page.evaluate(() => window.dispatchEvent(new Event('focus')));
	await expect(page.locator('.ct-reply')).toHaveCount(1);
	const farthest = await farthestMove();
	await page.screenshot({ path: info.outputPath('sent-later.png'), animations: 'disabled' });
	const room = await sheetRoom(page);
	console.log(`ROOM later ${JSON.stringify(room)}`);
	expect(farthest, 'pixels the word moved as the waiting reply landed').toBeLessThanOrEqual(1);
	expect(room.above, 'pixels the word is above the sheet').toBeGreaterThan(0);
});

test('opening the agents to tag in a new comment lifts the text above the sheet', async ({ page, request }, info) => {
	test.skip(info.project.name !== 'chromium-mobile');
	test.setTimeout(90_000);
	for (const name of ['Tag one', 'Tag two', 'Tag three', 'Tag four']) {
		const id = await createThread(request, `${name} ${Date.now()}`);
		const agent = await request.patch(`/api/agents/${id}`, { headers: { Authorization: `Bearer ${TEST_TOKEN}` }, data: { active: true, responsibility: 'Reviews the document.' } });
		expect(agent.ok(), await agent.text()).toBeTruthy();
	}
	await page.setViewportSize({ width: 393, height: 852 });
	await setDebugVersionOverlay(request, false);
	await openLiveDocument(page, await seedLiveDocument(request, 'tags-keep', DOC), 'Paragraph a0 with ordinary text in it.');
	await scrollWordTo(page, 'proseword', 0.6);
	const spot = (await placeOf(page, 'proseword'))!;
	await page.mouse.dblclick(spot.x, spot.y);
	await page.locator('.sel-comment').click();
	await page.getByPlaceholder('Comment, or @ to tag an agent').pressSequentially('@');
	await expect(page.getByRole('listbox', { name: 'Agents to tag' })).toBeVisible();
	await expect.poll(async () => (await sheetRoom(page)).above, { message: 'pixels the word is above the sheet' }).toBeGreaterThan(0);
	await pageAtRest(page);
	expect((await sheetRoom(page)).above, 'pixels the word stays above the sheet').toBeGreaterThan(0);
	await page.screenshot({ path: info.outputPath('tags.png'), animations: 'disabled' });
});

test('the visible area sliding under a sheet after a reply keeps the text above the sheet', async ({ page, request }, info) => {
	test.skip(info.project.name !== 'chromium-mobile');
	test.setTimeout(90_000);
	const field = await openThread(page, request, { width: 393, height: 852 }, 0.25);
	// A phone's keyboard shortens the visible area and slides it down the page; Chromium has no such keyboard, so its numbers are set here.
	const visible = (height: number, offsetTop: number) => page.evaluate(([height, offsetTop]) => {
		const view = window.visualViewport!, resized = view.height !== height;
		Object.defineProperty(view, 'height', { value: height, configurable: true });
		Object.defineProperty(view, 'offsetTop', { value: offsetTop, configurable: true });
		view.dispatchEvent(new Event(resized ? 'resize' : 'scroll'));
	}, [height, offsetTop]);
	await visible(520, 250);
	await field.fill('A reply.');
	await pageAtRest(page);
	await page.getByRole('button', { name: 'Send reply' }).click();
	await expect(page.locator('.ct-reply')).toHaveCount(1);
	await pageAtRest(page);
	await visible(520, 0);
	await expect.poll(async () => (await sheetRoom(page)).above, { message: 'pixels the word is above the sheet' }).toBeGreaterThan(0);
	await page.screenshot({ path: info.outputPath('slid.png'), animations: 'disabled' });
});
