import type { Locator } from '@playwright/test';
import { expect, test } from '../support/test';
import { commentEditor } from '../support/chatComments';
import { chatComposer, createThread, openAppPastLanding, sidebarThread, TEST_TOKEN, waitForWsConnected } from '../support/corsia';
import { injectMessage } from '../support/mock';

const LINE = 'The bank takes this order only from you, and it asks for the code it sends to your phone and the address the new card should go to. ';
test.use({ seedPerTest: true });

// The box normally clears its passage. A passage that fills the chat leaves no room beside it, and the box once opened there with no height.
for (const [width, height] of [[1440, 900], [1100, 480], [812, 375]] as const) test(`a comment on a passage that fills the chat opens whole, ${width}x${height}`, async ({ page, request }) => {
	test.skip(process.env.CORSIA_E2E_MOCK !== '1' || test.info().project.name !== 'chromium-desktop', 'Requires a disposable mock instance');
	const thread = await createThread(request, 'Long passage');
	const id = await injectMessage(request, thread, { role: 'assistant', content: LINE.repeat(200), metadata: { for_user: true } }, TEST_TOKEN);
	await openAppPastLanding(page);
	await sidebarThread(page, 'Long passage').click();
	await waitForWsConnected(page);
	await expect(page.locator(`[data-message-id="${id}"]`)).toBeVisible();
	await page.setViewportSize({ width, height });
	/** The conversation area: under the header, above the message box. */
	const area = () => page.evaluate(() => ({ top: document.querySelector('.shell-header')!.getBoundingClientRect().bottom, bottom: document.querySelector('.input-floater')!.getBoundingClientRect().top }));
	await expect.poll(async () => { const { top, bottom } = await area(); return bottom < height && bottom > top; }).toBe(true);
	// Up from the chat's end, so its scroll arrow is there for the box to stay clear of.
	const arrow = page.locator('.chat-scroll-control');
	await page.locator('.messages').first().evaluate((element) => { element.scrollTop -= 900; });
	await expect(arrow).toBeVisible();
	const drag = await page.evaluate(([id, { top, bottom }]) => {
		const body = document.querySelector(`[data-message-id="${id}"] .long-message-body`)!;
		const range = document.createRange(); range.selectNodeContents(body);
		// Lines whose end can be pressed: one under the strip above the message box would drag the selection out of the text.
		const lines = [...range.getClientRects()].filter((line) => line.width > 100 && line.top > top + 2 && line.bottom < bottom - 2 && body.contains(document.elementFromPoint(line.right - 4, line.top + line.height / 2)));
		const from = lines[0], to = lines[lines.length - 1];
		return { from: [from.left + 1, from.top + from.height / 2], to: [to.right - 4, to.top + to.height / 2] };
	}, [id, await area()] as const);
	await page.mouse.move(drag.from[0], drag.from[1]); await page.mouse.down();
	await page.mouse.move(drag.to[0], drag.to[1], { steps: 12 }); await page.mouse.up();
	await page.locator('.sel-comment').click();
	const card = page.locator('[data-popover]').filter({ has: page.locator('.comment-dialog') });
	/** The field and both buttons are fully in the window, where a press reaches them, top to bottom. */
	const pressable = () => card.evaluate((element) => {
		const parts = [...element.querySelectorAll('textarea, .actions button')];
		return parts.length === 3 && parts.every((part) => {
			const at = part.getBoundingClientRect();
			return at.top >= 0 && at.bottom <= innerHeight && [at.top + 2, at.bottom - 2].every((y) => part.contains(document.elementFromPoint(at.left + at.width / 2, y)));
		});
	});
	/** Pressable, inside the conversation area, and above the scroll arrow. */
	const whole = async () => {
		const { top, bottom } = await area(), clear = await arrow.evaluate((element) => element.getBoundingClientRect().top);
		const box = await card.evaluate((element) => { const at = element.getBoundingClientRect(); return { top: at.top, bottom: at.bottom }; });
		return await pressable() && box.top >= top && box.bottom <= Math.min(bottom, clear);
	};
	await expect.poll(whole).toBe(true);
	await commentEditor(page).fill('One\nTwo\nThree\nFour\nFive\nSix\nSeven');
	await expect.poll(whole).toBe(true);
	// The box covers the passage only while the passage is on screen: scrolled away, it hides, and it comes back whole with its words.
	const list = page.locator('.messages').first(), scrolled = () => list.evaluate((element) => element.scrollTop);
	const beside = await list.evaluate((element) => element.getBoundingClientRect().right - 40), from = await scrolled();
	await page.mouse.move(beside, (await area()).top + 40);
	await page.mouse.wheel(0, -20_000);
	await expect(card).toHaveJSProperty('inert', true);
	await expect.poll(scrolled).toBe(0);
	await page.mouse.wheel(0, from);
	await expect.poll(whole).toBe(true);
	await expect(commentEditor(page)).toHaveValue('One\nTwo\nThree\nFour\nFive\nSix\nSeven');
	// A window shorter than the box needs still leaves its field and both buttons whole.
	await commentEditor(page).click();
	await page.setViewportSize({ width, height: 260 });
	// Read once the box is in its new place and at rest: where it stood before the window shrank could pass for a moment.
	const at = () => card.evaluate((element) => { const box = element.getBoundingClientRect(); return `${box.top} ${box.bottom}`; });
	await expect.poll(async () => { const [top, bottom] = (await at()).split(' ').map(Number); return top >= (await area()).top && bottom <= 260; }).toBe(true);
	await expect.poll(async () => { const before = await at(); await page.waitForTimeout(250); return before === await at(); }).toBe(true);
	expect(await pressable()).toBe(true);
	await page.setViewportSize({ width, height });
	await expect.poll(whole).toBe(true);
	await card.getByRole('button', { name: 'Cancel', exact: true }).click();
	await expect(card).toHaveCount(0);
});

// A window shorter than the box needs: it starts under the header and runs down over the message box, taking only the room it needs.
// Where the two overlap the box is on top, by mouse and by touch, and neither one's words are lost.
for (const by of ['mouse', 'touch'] as const) test.describe(`by ${by}`, () => {
	test.use({ hasTouch: by === 'touch' });
	for (const short of [260, 240, 180]) test(`a comment box over the message box works and keeps both texts, ${short} high`, async ({ page, request }) => {
		test.skip(process.env.CORSIA_E2E_MOCK !== '1' || test.info().project.name !== 'chromium-desktop', 'Requires a disposable mock instance');
		const press = (target: Locator, options: { position?: { x: number; y: number } } = {}) => by === 'touch' ? target.tap(options) : target.click(options);
		const thread = await createThread(request, 'Long passage');
		const id = await injectMessage(request, thread, { role: 'assistant', content: LINE.repeat(80), metadata: { for_user: true } }, TEST_TOKEN);
		await openAppPastLanding(page);
		await sidebarThread(page, 'Long passage').click();
		await waitForWsConnected(page);
		await expect(page.locator(`[data-message-id="${id}"]`)).toBeVisible();
		await page.setViewportSize({ width: 1100, height: 480 });
		const message = chatComposer(page), card = page.locator('[data-popover]').filter({ has: page.locator('.comment-dialog') });
		await message.fill('Half a message');
		/** Start a comment on the whole passage, then cut the window down to where the box has to run over the message box. */
		const write = async (words: string | null, kept = '') => {
			await page.setViewportSize({ width: 1100, height: 480 });
			await page.locator(`[data-message-id="${id}"] .long-message-body`).evaluate((element) => { const range = document.createRange(); range.selectNodeContents(element); getSelection()!.removeAllRanges(); getSelection()!.addRange(range); });
			await press(page.locator('.sel-comment'));
			await expect(commentEditor(page)).toHaveValue(kept);
			if (words !== null) await commentEditor(page).fill(words);
			await page.setViewportSize({ width: 1100, height: short });
			// `over` is how far it runs past the message box's top; 'clear' that it is under the header and in the window, with every part pressable.
			await expect.poll(() => card.evaluate((element) => {
				const box = element.getBoundingClientRect(), header = document.querySelector('.shell-header')!.getBoundingClientRect(), floater = document.querySelector('.input-floater')!.getBoundingClientRect();
				const parts = [...element.querySelectorAll('textarea, .actions button')];
				const pressable = parts.length === 3 && parts.every((part) => { const at = part.getBoundingClientRect(); return [at.top + 2, at.bottom - 2].every((y) => part.contains(document.elementFromPoint(at.left + at.width / 2, y))); });
				return { over: box.bottom > floater.top, clear: box.top >= header.bottom && box.bottom <= innerHeight, pressable };
			})).toEqual({ over: true, clear: true, pressable: true });
		};
		// A press on the part of the message box still showing goes there, and the comment's words wait for the next time.
		await write('Which phone?');
		const field = (await message.boundingBox())!, box = (await card.boundingBox())!;
		expect(field.x + field.width).toBeGreaterThan(box.x + box.width + 20);
		await press(message, { position: { x: field.width - 10, y: field.height / 2 } });
		await expect(card).toHaveCount(0);
		await expect(message).toHaveText('Half a message');
		await write(null, 'Which phone?');
		await press(card.getByRole('button', { name: 'Cancel', exact: true }));
		await expect(card).toHaveCount(0);
		await expect(message).toHaveText('Half a message');
		await write('Which address?');
		await press(card.getByRole('button', { name: 'Comment', exact: true }));
		await expect(card).toHaveCount(0);
		await expect(page.locator(`[data-message-id="${id}"] .cm-comment-anchor`).first()).toBeAttached();
		await expect(message).toHaveText('Half a message');
	});
});

// The box goes to its new place and size in the frame the window's own size changes: nothing it needs is outside the window or over the header, even for a frame.
for (const by of ['mouse', 'touch'] as const) test.describe(`resized, by ${by}`, () => {
	test.use({ hasTouch: by === 'touch' });
	test('a comment box is whole on the first frame after the window changes size', async ({ page, request }) => {
		test.skip(process.env.CORSIA_E2E_MOCK !== '1' || test.info().project.name !== 'chromium-desktop', 'Requires a disposable mock instance');
		const thread = await createThread(request, 'Long passage');
		const id = await injectMessage(request, thread, { role: 'assistant', content: LINE.repeat(80), metadata: { for_user: true } }, TEST_TOKEN);
		await openAppPastLanding(page);
		await sidebarThread(page, 'Long passage').click();
		await waitForWsConnected(page);
		await expect(page.locator(`[data-message-id="${id}"]`)).toBeVisible();
		await page.setViewportSize({ width: 812, height: 700 });
		await page.locator(`[data-message-id="${id}"] .long-message-body`).evaluate((element) => { const range = document.createRange(); range.selectNodeContents(element); getSelection()!.removeAllRanges(); getSelection()!.addRange(range); });
		await page.locator('.sel-comment').click();
		const words = 'Which phone?';
		await commentEditor(page).fill(words);
		await commentEditor(page).evaluate((element: HTMLTextAreaElement) => element.setSelectionRange(5, 5));
		// The box's own entrance has ended, so any movement below is the resize's.
		await expect.poll(() => page.locator('[data-popover]').evaluate((element) => element.getAnimations().length)).toBe(0);
		// What each frame shows from the one the resize lands in, read in that frame's own animation callback, before it is drawn.
		await page.evaluate(() => {
			const frames: unknown[] = []; let left = 0;
			const read = () => {
				const card = document.querySelector('[data-popover]:has(.comment-dialog)')!, box = card.getBoundingClientRect(), field = card.querySelector('textarea')!;
				const parts = [...card.querySelectorAll('textarea, .actions button')].map((part) => part.getBoundingClientRect());
				frames.push({ top: Math.round(box.top), bottom: Math.round(box.bottom), window: innerHeight, whole: parts.length === 3 && parts.every((part) => part.top >= 0 && part.bottom <= innerHeight), clear: box.top >= document.querySelector('.shell-header')!.getBoundingClientRect().bottom, opacity: getComputedStyle(card).opacity, caret: document.activeElement === field ? field.selectionStart : null });
				if (--left > 0) requestAnimationFrame(read);
			};
			addEventListener('resize', () => { frames.length = 0; const running = left > 0; left = 30; if (!running) requestAnimationFrame(read); });
			Object.assign(window, { framesAfterResize: frames });
		});
		type Frame = { top: number; bottom: number; window: number; whole: boolean; clear: boolean; opacity: string; caret: number | null };
		for (const [width, height] of [[812, 260], [812, 180], [812, 375], [1100, 240], [812, 700], [812, 180], [812, 700]] as const) {
			await page.setViewportSize({ width, height });
			const read = () => page.evaluate(() => (window as unknown as { framesAfterResize: Frame[] }).framesAfterResize);
			await expect.poll(async () => { const frames = await read(); return frames.length === 30 && frames[0].window === height; }).toBe(true);
			const frames = await read(), last = frames[29];
			for (const frame of frames) expect(frame).toEqual({ top: last.top, bottom: last.bottom, window: height, whole: true, clear: true, opacity: '1', caret: 5 });
		}
	});
});

// The phone's sheet by touch: a full-height field and both buttons stay in a window down to 180 high, as a keyboard leaves on a phone held sideways.
test.describe('by touch, on a phone', () => {
	test.use({ hasTouch: true });
	test('a comment sheet keeps its field and buttons whole in a short window', async ({ page, request }) => {
		test.skip(process.env.CORSIA_E2E_MOCK !== '1' || test.info().project.name !== 'chromium-desktop', 'Requires a disposable mock instance');
		const thread = await createThread(request, 'Long passage');
		const id = await injectMessage(request, thread, { role: 'assistant', content: LINE.repeat(80), metadata: { for_user: true } }, TEST_TOKEN);
		await openAppPastLanding(page);
		await sidebarThread(page, 'Long passage').click();
		await waitForWsConnected(page);
		await expect(page.locator(`[data-message-id="${id}"]`)).toBeVisible();
		await page.setViewportSize({ width: 393, height: 852 });
		await page.locator(`[data-message-id="${id}"] .long-message-body`).evaluate((element) => { const range = document.createRange(); range.selectNodeContents(element); getSelection()!.removeAllRanges(); getSelection()!.addRange(range); });
		await page.locator('.sel-comment').tap();
		await commentEditor(page).fill('Which phone?');
		/** The field, Cancel and Comment are whole and can be pressed at both ends. */
		const whole = () => expect.poll(() => page.locator('.comment-dialog').evaluate((element) => [...element.querySelectorAll('textarea, .actions button')].map((part) => {
			const at = part.getBoundingClientRect();
			return at.height >= 44 && at.bottom <= innerHeight && [at.top + 2, at.bottom - 2].every((y) => part.contains(document.elementFromPoint(at.left + at.width / 2, y)));
		}))).toEqual([true, true, true]);
		for (const [width, height] of [[393, 220], [393, 180], [667, 180]] as const) {
			await page.setViewportSize({ width, height });
			await whole();
		}
		// Under a phone's status bar or notch, a sheet that takes more than its usual share still stops below it.
		for (const [width, height, inset] of [[393, 220, 47], [393, 180, 24]] as const) {
			await page.setViewportSize({ width, height });
			await page.evaluate((inset) => document.documentElement.style.setProperty('--safe-top', `${inset}px`), inset);
			await expect.poll(() => page.locator('.drawer-panel').evaluate((element) => Math.round(element.getBoundingClientRect().top))).toBeGreaterThanOrEqual(inset);
			await whole();
		}
	});
});

// Short of room, the quote goes as a whole: a post that is refused adds a line to a full box, and the quote was once squeezed to a cut strip.
test('a refused comment in a short window shows its quote whole or not at all, with its words and its reason', async ({ page, request }) => {
	test.skip(process.env.CORSIA_E2E_MOCK !== '1' || test.info().project.name !== 'chromium-desktop', 'Requires a disposable mock instance');
	const thread = await createThread(request, 'Long passage');
	const id = await injectMessage(request, thread, { role: 'assistant', content: LINE.repeat(80), metadata: { for_user: true } }, TEST_TOKEN);
	await openAppPastLanding(page);
	await sidebarThread(page, 'Long passage').click();
	await waitForWsConnected(page);
	await expect(page.locator(`[data-message-id="${id}"]`)).toBeVisible();
	await page.route('**/chat-comments', (route) => route.request().method() === 'POST' ? route.fulfill({ status: 409, json: { detail: 'comment_quote_gone' } }) : route.continue());
	await page.setViewportSize({ width: 812, height: 375 });
	await page.locator(`[data-message-id="${id}"] .long-message-body`).evaluate((element) => { const range = document.createRange(); range.selectNodeContents(element); getSelection()!.removeAllRanges(); getSelection()!.addRange(range); });
	await page.locator('.sel-comment').click();
	const dialog = page.locator('.comment-dialog');
	/** Whether the quote's line is drawn whole, gone (moved outside its clip), or cut. */
	const quote = () => dialog.evaluate((element) => {
		const clip = element.querySelector('[data-composer-quote]')!.getBoundingClientRect(), line = element.querySelector('.quote-line')!.getBoundingClientRect();
		return line.left >= clip.right - 1 ? 'gone' : line.bottom <= clip.bottom + 0.5 ? 'whole' : 'cut';
	});
	await expect.poll(quote).toBe('whole');
	const words = 'One\nTwo\nThree\nFour\nFive\nSix\nSeven';
	await commentEditor(page).fill(words);
	expect(await quote()).not.toBe('cut');
	await dialog.getByRole('button', { name: 'Comment', exact: true }).click();
	await expect(dialog.getByRole('alert')).toBeVisible();
	await expect.poll(quote).not.toBe('cut');
	await expect(commentEditor(page)).toHaveValue(words);
	expect(await dialog.evaluate((element) => [...element.querySelectorAll('textarea, .actions button, [role="alert"]')].every((part) => { const at = part.getBoundingClientRect(); return at.top >= document.querySelector('.shell-header')!.getBoundingClientRect().bottom && at.bottom <= innerHeight; }))).toBe(true);
});

// A selection that runs past the window once drew its Comment button under the message box or off the screen, so no comment could be started.
for (const [width, height] of [[1440, 900], [393, 852], [812, 375]] as const) test(`a selection that runs past the window keeps its Comment button in the conversation, ${width}x${height}`, async ({ page, request }) => {
	test.skip(process.env.CORSIA_E2E_MOCK !== '1' || test.info().project.name !== 'chromium-desktop', 'Requires a disposable mock instance');
	const thread = await createThread(request, 'Long passage');
	const id = await injectMessage(request, thread, { role: 'assistant', content: LINE.repeat(80), metadata: { for_user: true } }, TEST_TOKEN);
	await openAppPastLanding(page);
	await sidebarThread(page, 'Long passage').click();
	await waitForWsConnected(page);
	await expect(page.locator(`[data-message-id="${id}"]`)).toBeVisible();
	await page.setViewportSize({ width, height });
	await page.locator('.messages').first().evaluate((element) => { element.scrollTop = 0; });
	const body = page.locator(`[data-message-id="${id}"] .long-message-body`);
	await expect.poll(() => body.evaluate((element) => element.getBoundingClientRect().bottom > innerHeight)).toBe(true);
	await body.evaluate((element) => { const range = document.createRange(); range.selectNodeContents(element); getSelection()!.removeAllRanges(); getSelection()!.addRange(range); });
	const button = page.locator('.sel-comment');
	await expect.poll(() => button.evaluate((element) => {
		const box = element.getBoundingClientRect(), top = document.querySelector('.shell-header')!.getBoundingClientRect().bottom, bottom = document.querySelector('.input-floater')!.getBoundingClientRect().top;
		return box.height === (element as HTMLElement).offsetHeight && box.top >= top && box.bottom <= bottom && element.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2));
	})).toBe(true);
	await button.click();
	await expect(page.getByRole('dialog', { name: 'New comment' })).toBeVisible();
});
