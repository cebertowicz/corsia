import { test } from '../support/test';
import { expect, type Page } from '@playwright/test';
import { openThread, pageAtRest, placeOf, sheetRoom, watchWord } from '../support/commentedWord';

/** A reply from a phone's sheet leaves the page where the reader has it, whenever it lands. The keyboard still lifts the text above the sheet. */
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

/**
 * Holds everything the page has asked to do in its next frame until the returned call, so what happens in between is met in one frame, as
 * when a reply lands in the very frame the draft wraps.
 */
async function holdFrame(page: Page): Promise<() => Promise<void>> {
	const frame = await page.evaluateHandle(() => {
		const { requestAnimationFrame: ask, cancelAnimationFrame: drop } = window, held = new Map<number, FrameRequestCallback>();
		let next = -1;
		window.requestAnimationFrame = (run) => { held.set(next, run); return next--; };
		window.cancelAnimationFrame = (id) => { if (!held.delete(id)) drop.call(window, id); };
		return () => {
			Object.assign(window, { requestAnimationFrame: ask, cancelAnimationFrame: drop });
			ask.call(window, (now) => held.forEach((run) => run(now)));
		};
	});
	return () => frame.evaluate((release) => release());
}

/** Taller than any room above a phone's sheet, so once it lands only the text above limits the sheet. */
const TALL_REPLY = Array.from({ length: 60 }, (_, i) => `Reply line ${i}`).join('\n');

for (const lands of [false, true]) {
	test(`the draft growing by lines ${lands ? 'in the frame a long reply lands' : 'alone'} leaves the page where it is`, async ({ page, request }, info) => {
		test.skip(info.project.name !== 'chromium-mobile');
		test.setTimeout(90_000);
		const field = await openThread(page, request, { width: 393, height: 852 }, 0.5);
		// Written short and stored long: writing it long would first take the text to the top, with no room left to lose. The word stands
		// mid-screen, so the reply fills all the room the sheet has below it.
		let land = () => {};
		const held = new Promise<void>((done) => { land = done; });
		await page.route('**/api/artifacts/*/comments*', async (route) => {
			if (route.request().method() !== 'POST') return route.continue();
			await held;
			await route.continue({ postData: { ...route.request().postDataJSON(), body: TALL_REPLY } });
		});
		await field.fill('A reply.');
		await page.getByRole('button', { name: 'Send reply' }).click();
		await field.fill('Next');
		await pageAtRest(page);
		const farthestMove = await watchWord(page, 'proseword'), from = (await field.boundingBox())!.height;
		const release = await holdFrame(page);
		await field.fill('Next\nand\nmore');
		await expect.poll(async () => (await field.boundingBox())!.height, { message: 'the field grew' }).toBeGreaterThan(from);
		if (lands) { land(); await expect(page.locator('.ct-reply')).toHaveCount(1); }
		await release();
		const farthest = await farthestMove();
		await page.screenshot({ path: info.outputPath(`wrapped-${lands ? 'with-reply' : 'alone'}.png`), animations: 'disabled' });
		const room = await sheetRoom(page);
		land();
		expect(farthest, 'pixels the word moved').toBeLessThanOrEqual(1);
		expect(room.above, 'pixels the word is above the sheet').toBeGreaterThan(0);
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
