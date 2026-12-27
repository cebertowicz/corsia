import path from 'node:path';
import type { Page } from '@playwright/test';
import { test, expect } from '../support/test';
import { allowSaves, backToList, chatWithItem, isPhone, line, nextItem, openActivity, openChat, refuse, row, size, TYPED, typeInItem } from '../support/activityItems';
import { loginByUrl } from '../support/corsia';
import { enterDocumentEdit } from '../support/documentReading';
import { settled } from '../support/reviewFixtures';

/** Where the line for a document that didn't save sits, and what its coming and going does to the text on screen. */
test.use({ seedPerTest: true, colorScheme: 'light' });
test.afterEach(allowSaves);

const shot = (page: Page, name: string) =>
	page.screenshot({ path: path.join(process.env.ACTIVITY_OUT ?? test.info().outputDir, `${name}-${size().width}.png`), animations: 'disabled' });

/**
 * From now on, each height on screen at which any frame draws the chat's document line holding `words`. Read just after each
 * paint: earlier in a frame the pane can already have moved while the editor's own correction for it is still to run.
 */
async function watchText(page: Page, words: string) {
	await page.evaluate((wanted) => {
		const seen: number[] = [];
		(window as unknown as { textTops: number[] }).textTops = seen;
		const { port1, port2 } = new MessageChannel();
		const look = () => port2.postMessage(null);
		port1.onmessage = () => {
			const found = [...document.querySelectorAll('.leaf-col .cm-line')].find((node) => node.textContent!.includes(wanted));
			const top = found && Math.round(found.getBoundingClientRect().top);
			if (top !== undefined && seen.at(-1) !== top) seen.push(top);
			requestAnimationFrame(look);
		};
		look();
	}, words);
	return () => page.evaluate(() => (window as unknown as { textTops: number[] }).textTops);
}

const setNotice = (page: Page, on: boolean) => page.evaluate(async (shown) => {
	const { securityAlert } = await import('/src/lib/stores/connection.ts' as string);
	securityAlert.set(shown ? { date: '2026-01-01', vulns: 2, errors: 1, report: '/audit.md' } : null);
}, on);

/** Leaves an item whose text the server refuses, for `next`, so the line is up. */
async function leaveUnsaved(page: Page, name: string, item: Parameters<typeof refuse>[0], next: { body: string }) {
	await openActivity(page);
	await row(page, `Check ${name}`).click();
	refuse(item, true);
	await typeInItem(page, item.body);
	await backToList(page);
	await row(page, 'Check next').click();
	await expect(page.locator('.pane-col .cm-content')).toContainText(next.body);
	await expect(line(page)).toBeVisible();
}

for (const how of ['typing', 'selecting'] as const) test(`${how} at the top of a document, a notice coming and going leaves the text still`, async ({ page, request }) => {
	page.setDefaultTimeout(15_000);
	await page.setViewportSize(size());
	const { title, own } = await chatWithItem(page, request, 'whiskey');
	await loginByUrl(page);
	if (isPhone()) await page.getByRole('button', { name: 'Toggle sidebar' }).click();
	await page.getByText(title, { exact: true }).first().click();
	const text = page.locator('.leaf-col .cm-content');
	// The words can end up inside the body's own, where a phone wraps it.
	const first = text.locator('.cm-line').filter({ hasText: 'Only in' }).first();
	await expect(text).toContainText(own.body);
	await settled(page);
	if (how === 'typing') {
		if (isPhone()) await enterDocumentEdit(page);
		await first.click();
		await page.keyboard.press('End');
	} else await first.evaluate((node) => document.getSelection()!.selectAllChildren(node));
	await page.waitForTimeout(500);

	const tops = await watchText(page, 'Only in');
	const capsule = page.locator('.status-notices .notice.security');
	await setNotice(page, true);
	await expect(capsule).toBeVisible();
	if (how === 'typing') await page.keyboard.type(' and on it goes', { delay: 60 });
	await page.waitForTimeout(800);
	await shot(page, `notice-${how}`);
	const under = await first.boundingBox();
	const notice = (await capsule.boundingBox())!;
	if (isPhone()) expect(under!.y, 'the line they are in stays clear of the notice').toBeGreaterThanOrEqual(notice.y + notice.height);
	await setNotice(page, false);
	await expect(capsule).toHaveCount(0);
	await page.waitForTimeout(800);
	expect(await tops(), 'heights the text was drawn at').toHaveLength(1);
});

test('after setting an item aside, the line keeps off the next chat’s document', async ({ page, request }) => {
	test.skip(isPhone(), 'a phone shows the chat or its document, never both');
	page.setDefaultTimeout(15_000);
	await page.setViewportSize(size());
	const { item } = await chatWithItem(page, request, 'xray');
	const other = await chatWithItem(page, request, 'yankee');
	const next = await nextItem(page, request, 'next');
	await loginByUrl(page);
	await leaveUnsaved(page, 'xray', item, next);
	await page.getByRole('tabpanel', { name: /Your tasks/ }).getByRole('button', { name: 'Set aside Check next' }).click();
	await page.getByRole('menuitem', { name: /^Later/ }).click();
	await expect(row(page, 'Check next')).toHaveCount(0);
	await openChat(page, other.title);
	await expect(page.locator('.leaf-col .cm-content')).toContainText(other.own.body);
	await settled(page);
	await page.waitForTimeout(1500);
	await shot(page, 'line-after-aside');
	const notice = (await line(page).boundingBox())!, leaf = (await page.locator('.leaf-col').boundingBox())!;
	expect(notice.x + notice.width, 'its right edge, left of the document').toBeLessThanOrEqual(leaf.x);
});

for (const from of ['another chat', 'the same chat'] as const) test(`Open from ${from} draws the document where it stays`, async ({ page, request }) => {
	page.setDefaultTimeout(15_000);
	await page.setViewportSize(size());
	const { title, own, item } = await chatWithItem(page, request, 'zulu');
	const other = await chatWithItem(page, request, 'yankee');
	const next = await nextItem(page, request, 'next');
	await loginByUrl(page);
	await leaveUnsaved(page, 'zulu', item, next);
	await openChat(page, from === 'the same chat' ? title : other.title);
	await expect(page.locator('.leaf-col .cm-content')).toContainText(from === 'the same chat' ? own.body : other.own.body);
	await settled(page);
	const open = line(page).getByRole('button', { name: 'Open' });
	await expect(open).toBeEnabled();
	await page.waitForTimeout(500);

	const tops = await watchText(page, TYPED.trim());
	await open.click();
	await expect(page.locator('.leaf-col .cm-content')).toContainText(TYPED.trim());
	await page.waitForTimeout(1200);
	await expect(page.locator('.status-notices .notice')).toHaveCount(0);
	await shot(page, `opened-from-${from.replaceAll(' ', '-')}`);
	expect(await tops(), 'heights the text was drawn at').toHaveLength(1);
});
