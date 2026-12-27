import { closeComments, expectCommentsShown, openComments } from '../support/commentDrawer';
import { test } from '../support/test';
import { expect } from '@playwright/test';
import { createComment, openLiveDocument, seedLiveDocument } from '../support/liveDocument';
import { routeDocumentSaves } from '../support/docSaveCue';
import { enterDocumentEdit } from '../support/documentReading';
import type { Page } from '@playwright/test';

/** Whether the Comment button's box overlaps any rectangle the selected text is drawn in. */
const coversSelection = (page: Page) => page.evaluate(() => {
	const button = document.querySelector('.sel-comment')!.getBoundingClientRect();
	const selection = document.getSelection();
	const rects = selection && selection.rangeCount ? [...selection.getRangeAt(0).getClientRects()] : [];
	return rects.some((rect) => rect.width > 0 && rect.left < button.right && rect.right > button.left && rect.top < button.bottom && rect.bottom > button.top);
});

for (const width of [1440, 393]) {
	test(`@surface:live-document the selection Comment button stays inside the document column and clickable at ${width}`, async ({ page, request, context }) => {
		// Held until measured, not for a fixed time: a busy page can take longer than any delay to show the cue.
		const saves = await routeDocumentSaves(context);
		saves.hold();
		await page.setViewportSize({ width, height: width > 500 ? 960 : 852 });
		const stamp = `clamp-${Date.now().toString(36)}`;
		const words = Array.from({ length: 60 }, (_, index) => `word${index}`).join(' ');
		// Fixed and short: a heading that wraps at 393 px would have only one of its two lines selected below (#3023).
		const title = 'Clamp heading';
		const body = `# ${title}\n\n${words}\n`;
		const seeded = await seedLiveDocument(request, stamp, body);
		// An existing comment opens the comments pane beside the document.
		await createComment(request, seeded, 'word50', `Existing ${stamp}`);
		await openLiveDocument(page, seeded, `# ${title}`);
		const commentsPill = page.getByRole('button', { name: /^1 comment\b/ });
		// The pill mounts after the comment thread loads; start the held save only once it is there, or the cue can end first.
		await expect(commentsPill).toBeVisible();
		// This journey types and saves; a touch project opens the document in Reading, so choose Edit first (a no-op with a mouse).
		await enterDocumentEdit(page);
		const editor = page.locator('.cm-content');
		await editor.click();
		await page.keyboard.press('End');
		await page.keyboard.type(' saved');
		await page.keyboard.press('ControlOrMeta+S');
		const saving = page.getByText('Saving…', { exact: true });
		await expect(saving).toBeVisible();
		const [savingBox, commentsPillBox] = await Promise.all([saving.boundingBox(), commentsPill.boundingBox()]);
		expect(savingBox!.x + savingBox!.width, 'save status ends before the comment pill starts').toBeLessThanOrEqual(commentsPillBox!.x);
		saves.release();
		await expect(page.getByText('✓ Saved', { exact: true })).toBeVisible();
		// A selection that ends just inside the right edge of a full-width visual line puts the
		// button's natural position beyond the column. Backing off the wrap point keeps the end on
		// that line, since the wrap point itself reports the next line's start.
		const firstLine = page.locator('.cm-line').filter({ hasText: 'word0 word1' });
		// A comment marker owns the rail; begin in the line's reserved text inset, not its box's left edge.
		const textInset = await firstLine.evaluate((line) => Number.parseFloat(getComputedStyle(line.parentElement!).paddingLeft));
		await firstLine.click({ position: { x: textInset + 1, y: 2 } });
		await page.keyboard.press('Home');
		await page.keyboard.press('Shift+End');
		for (let step = 0; step < 3; step += 1) await page.keyboard.press('Shift+ArrowLeft');
		const button = page.locator('.sel-comment');
		await expect(button).toBeVisible();
		// The button follows the selection's end; wait for the visual line to be fully selected.
		await expect.poll(() => page.evaluate(() => document.getSelection()?.toString().length ?? 0)).toBeGreaterThan(30);
		const column = (await page.locator('.doc-main').boundingBox())!;
		// #3261: a mouse keeps the floating button beside the selection; a touch screen offers
		// Comment only in a bar fixed at the bottom of the visible screen.
		const touch = await page.evaluate(() => matchMedia('(pointer: coarse)').matches);
		let box = (await button.boundingBox())!;
		if (touch) {
			const bar = page.locator('.touch-comment-bar.offered');
			await expect(bar).toBeVisible();
			await expect(page.locator('.sel-comment')).toHaveCount(1);
			await expect.poll(async () => { const drawn = (await button.boundingBox())!; return drawn.height >= 44 && drawn.width >= 44; }, { message: 'the button is a 44 px target' }).toBe(true);
			// The bar's button settles after the bar appears; read its box after those waits, not before them.
			box = (await button.boundingBox())!;
			const geometry = await bar.evaluate((element) => {
				const rect = element.getBoundingClientRect(), viewport = window.visualViewport!;
				return { bottom: rect.bottom, visibleBottom: viewport.offsetTop + viewport.height };
			});
			expect(Math.abs(geometry.bottom - geometry.visibleBottom), 'the bar sits at the bottom of the visible screen').toBeLessThanOrEqual(1);
			expect(box.x, 'button starts inside the column').toBeGreaterThanOrEqual(column.x);
			expect(box.x + box.width, 'button ends inside the column').toBeLessThanOrEqual(column.x + column.width);
		} else {
			await expect.poll(async () => (await button.boundingBox())!.x, { message: 'the button follows the end of the selected line' }).toBeGreaterThan(column.x + column.width * 0.5);
			box = (await button.boundingBox())!;
			expect(box.x, 'button starts inside the column').toBeGreaterThanOrEqual(column.x);
			expect(box.x + box.width, 'button ends inside the column').toBeLessThanOrEqual(column.x + column.width);
		}
		const hit = await page.evaluate(({ x, y }) => document.elementFromPoint(x, y)?.closest('.sel-comment') !== null, { x: box.x + box.width / 2, y: box.y + box.height / 2 });
		expect(hit, 'the button is the element under its own centre').toBe(true);
		expect(await coversSelection(page), 'the button covers none of the selected text').toBe(false);
		// A heading's larger line is selected whole: the button still sits clear of it.
		const heading = page.locator('.cm-line').filter({ hasText: title });
		await heading.click();
		await page.keyboard.press('Home');
		await page.keyboard.press('Shift+End');
		await expect(button).toBeVisible();
		await expect.poll(() => page.evaluate(() => document.getSelection()?.toString().length ?? 0)).toBeGreaterThan(10);
		expect(await coversSelection(page), 'the button covers none of the selected heading').toBe(false);
		await firstLine.click({ position: { x: textInset + 1, y: 2 } });
		await page.keyboard.press('Home');
		await page.keyboard.press('Shift+End');
		for (let step = 0; step < 3; step += 1) await page.keyboard.press('Shift+ArrowLeft');
		await expect(button).toBeVisible();
		const comments = page.getByRole('region', { name: 'Document comments', exact: true });
		await openComments(page, /^1 comment\b/);
		await expectCommentsShown(comments);
		await expect(button).toHaveCount(0);
		await closeComments(comments);
		await expect(comments).toHaveCount(0);
		// Closing restores the still-valid selection on both mobile and desktop.
		await expect(button).toBeVisible();
		await button.click();
		if (width === 393) await expect(page.getByRole('heading', { name: 'New comment', exact: true })).toBeVisible();
		await expect(page.getByPlaceholder('Comment, or @ to tag an agent')).toBeVisible();
	});
}
