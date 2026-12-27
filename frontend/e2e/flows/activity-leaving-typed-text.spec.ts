import type { Page } from '@playwright/test';
import { test, expect } from '../support/test';
import { chatWithItem, isPhone, openActivity, openChat, backToList, row, TYPED, typeInItem } from '../support/activityItems';
import { loginByUrl, sidebarThread } from '../support/corsia';
import { backToChat, openFilesButton } from '../support/documentBar';
import { serverText } from '../support/documentOpen';
import { selectReadingPassage } from '../support/phoneReading';
import { settled } from '../support/reviewFixtures';

test.use({ seedPerTest: true });

/** From now on, the most files any frame shows open: tabs at a desk, the count in the header's button on a phone. */
async function watchOpenFiles(page: Page) {
	await page.evaluate(() => {
		const seen = { most: 0, frames: 0 };
		(window as unknown as { openFiles: typeof seen }).openFiles = seen;
		const look = () => {
			const counted = [...document.querySelectorAll('button[aria-label*="Open files, "]')].map((button) => Number(button.getAttribute('aria-label')!.split('Open files, ')[1]));
			seen.most = Math.max(seen.most, document.querySelectorAll('.leaf-col .tab-wrap').length, ...counted);
			seen.frames += 1;
			requestAnimationFrame(look);
		};
		look();
	});
	return () => page.evaluate(() => (window as unknown as { openFiles: { most: number; frames: number } }).openFiles);
}

test('text typed in an item saves without its tab showing in the chat', async ({ page, request }) => {
	page.setDefaultTimeout(15_000);
	await page.setViewportSize(isPhone() ? { width: 393, height: 852 } : { width: 1440, height: 900 });
	const { title, own, item } = await chatWithItem(page, request, 'sierra');
	await loginByUrl(page);

	const ownName = page.locator('.leaf-col .tab-wrap.active [data-testid="middle-name-shown"]');
	let nameBefore: string | null = null;
	if (!isPhone()) {
		await sidebarThread(page, title).click();
		await expect(page.locator('.leaf-col .cm-content')).toContainText(own.body);
		await settled(page);
		nameBefore = await ownName.textContent();
	}

	await openActivity(page);
	await row(page, 'Check sierra').click();
	await typeInItem(page, item.body);
	await backToList(page);
	if (isPhone()) await page.getByRole('button', { name: 'Toggle sidebar' }).click();
	const openFiles = await watchOpenFiles(page);
	await sidebarThread(page, title).click();
	await expect(page.locator('.leaf-col .cm-content')).toContainText(own.body);
	if (isPhone()) await expect(openFilesButton(page, 1)).toBeVisible();
	await expect.poll(() => serverText(request, item), { message: 'what was typed is saved' }).toContain(TYPED.trim());
	await settled(page);
	const seen = await openFiles();
	expect(seen.frames, 'frames were watched').toBeGreaterThan(5);
	expect(seen.most, 'the chat never shows the item’s tab beside its own').toBe(1);
	if (!isPhone()) expect(await ownName.textContent(), 'its own tab keeps its whole name').toBe(nameBefore);
});

test('an unsent comment is there when its document is opened again after a visit to the chat', async ({ page, request }) => {
	page.setDefaultTimeout(15_000);
	await page.setViewportSize(isPhone() ? { width: 393, height: 852 } : { width: 1440, height: 900 });
	const { title, own, item } = await chatWithItem(page, request, 'lima');
	await loginByUrl(page);
	await openActivity(page);
	await row(page, 'Check lima').click();
	await expect(page.locator('.pane-col .cm-content')).toContainText(item.body);
	await settled(page);
	await selectReadingPassage(page, item.body);
	await page.locator('.sel-comment').first().click();
	const box = page.getByPlaceholder('Comment, or @ to tag an agent');
	await box.fill('Not sent yet');
	if (isPhone()) await page.getByRole('dialog').getByRole('button', { name: 'Close', exact: true }).click();
	await openChat(page, title);
	if (!isPhone()) await expect(page.locator('.leaf-col .cm-content')).toContainText(own.body);
	await expect(box).toBeHidden();
	if (isPhone()) await backToChat(page).click();
	await openActivity(page);
	// At a desk the item is still open there; a phone comes back to the list.
	if (isPhone()) await row(page, 'Check lima').click();
	await expect(box).toHaveValue('Not sent yet');
});
