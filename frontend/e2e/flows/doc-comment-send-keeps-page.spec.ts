import { test } from '../support/test';
import { createThread, TEST_TOKEN } from '../support/corsia';
import { expect } from '@playwright/test';
import { openLiveDocument, seedLiveDocument } from '../support/liveDocument';
import { enterDocumentEdit } from '../support/documentReading';
import { longPressThenSelect } from '../support/tableCells';
import { setDebugVersionOverlay } from '../support/heldComments';
import { DOC, pageAtRest, placeOf, scrollWordTo, sheetRoom, watchWord } from '../support/commentedWord';

/**
 * Sending a comment leaves the page where the reader has it: on a word low in a table cell taller than the window, on a line the
 * pane's edge cuts, late in a paragraph that starts above the view, after the reader scrolled away from the text while writing, and
 * after a long comment. The reader's own writing still lifts the text above the sheet.
 */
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
