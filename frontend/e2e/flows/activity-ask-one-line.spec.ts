import path from 'node:path';
import type { Page } from '@playwright/test';
import { test, expect } from '../support/test';
import { openThreadView, postLinks, watchSocket } from '../support/documentOpen';
import { raiseAsk } from '../support/reviewAsk';

const LONG = 'Read the four wording changes at the top and say yes or no to each one. The rest of the page is background you can skip. '
	+ 'If you say no to one, tell me which words you would rather see, and I will bring back only that line before anything ships.';

const card = (page: Page) => page.locator('[data-ask-card]');

/** The card's height, how many lines its question shows, and the share of the window left between the document's top and the card. */
const measure = (page: Page) => card(page).evaluate((el) => {
	const text = el.querySelector<HTMLElement>('.rb-dock-text')!;
	const canvas = el.closest<HTMLElement>('.document-canvas')!.getBoundingClientRect();
	const box = el.getBoundingClientRect();
	return {
		card: Math.round(box.height),
		lines: Math.round(text.getBoundingClientRect().height / parseFloat(getComputedStyle(text).lineHeight)),
		top: Math.round(canvas.top),
		readable: Math.round((box.top - canvas.top) / window.innerHeight * 1000) / 10,
	};
});

test('A long ask in Activity rests on one line on a phone, and a tap opens and closes it', async ({ page, request }, info) => {
	test.skip(info.project.name !== 'chromium-mobile', 'the card docks on a phone');
	test.setTimeout(180_000);
	const shot = async (name: string) => {
		if (process.env.ACTIVITY_OUT) await page.screenshot({ path: path.join(process.env.ACTIVITY_OUT, `${name}.png`), animations: 'disabled' });
	};
	await page.setViewportSize({ width: 393, height: 852 });
	const { threadId, a } = await openThreadView(page, request, watchSocket(page), 'activity-ask');
	await postLinks(page, request, `[Open document](<${a.docPath}>)`);
	raiseAsk(threadId, a.artifactId, LONG);
	await page.getByRole('button', { name: 'Toggle sidebar' }).click();
	await page.getByRole('navigation', { name: 'Global' }).getByRole('button', { name: 'Activity' }).click();
	const row = page.locator('[data-activity-row]').first();
	await expect(row).toBeVisible({ timeout: 20_000 });
	// The grey line starts where its title starts.
	const lefts = await row.evaluate((el) => ['strong', '.sub .src'].map((selector) => {
		const range = document.createRange();
		range.selectNodeContents(el.querySelector(selector)!);
		return range.getBoundingClientRect().left;
	}));
	await shot('list');
	await row.click();
	await expect(page.locator('.pane-col .cm-content')).toContainText(a.body);
	await expect(card(page)).toBeVisible();
	const rest = await measure(page);
	// The asker's name and a dot lead the question on its one line.
	await expect.soft(card(page).locator('.rb-dock-who')).toBeVisible();
	await expect.soft(card(page).locator('.rb-dock-sep')).toBeVisible();
	await shot('rest');
	await card(page).locator('.rb-dock-ask').click();
	const open = await measure(page);
	await shot('open');
	await card(page).locator('.rb-dock-ask').click();
	const closed = await measure(page);
	// The height a software keyboard leaves (852 less 336): a layout simulation, not a real keyboard.
	await page.setViewportSize({ width: 393, height: 516 });
	const keyboard = await measure(page);
	await shot('keyboard-height');
	console.info('ASK_NUMBERS', JSON.stringify({ lefts, rest, open, closed, keyboard }));
	expect.soft(Math.abs(lefts[0] - lefts[1]), 'the grey line starts under its title').toBeLessThan(0.75);
	expect.soft(rest.lines, 'the question rests on one line').toBe(1);
	expect.soft(rest.card, 'the resting card stays small').toBeLessThanOrEqual(108);
	expect.soft(open.lines, 'a tap shows the whole question').toBeGreaterThan(2);
	expect.soft(closed, 'a second tap closes it').toEqual(rest);
});
