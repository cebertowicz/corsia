import { chmodSync, mkdirSync } from 'node:fs';
import path from 'node:path';
import type { APIRequestContext, Page } from '@playwright/test';
import { test, expect } from '../support/test';
import { createThread, loginByUrl, sidebarThread } from '../support/corsia';
import { backToChat, openFilesButton } from '../support/documentBar';
import { createDocument, serverText } from '../support/documentOpen';
import { enterDocumentEdit } from '../support/documentReading';
import { selectReadingPassage } from '../support/phoneReading';
import { raiseAsk } from '../support/reviewAsk';
import { settled } from '../support/reviewFixtures';

test.use({ seedPerTest: true });

const TYPED = ' Typed on the way out.';

const isPhone = () => test.info().project.name === 'chromium-mobile';
const row = (page: Page, text: string) => page.locator('[data-activity-row]').filter({ hasText: text });

async function openActivity(page: Page) {
	if (isPhone()) await page.getByRole('button', { name: 'Toggle sidebar' }).click();
	await page.getByRole('navigation', { name: 'Global' }).getByRole('button', { name: 'Activity' }).click();
}

/** From an item to the list on a phone; at a desk the list is already beside it. */
async function backToList(page: Page) {
	if (isPhone()) await page.locator('main').getByRole('button', { name: /^Your tasks|^Notifications/ }).click();
}

async function openChat(page: Page, title: string) {
	await backToList(page);
	if (isPhone()) await page.getByRole('button', { name: 'Toggle sidebar' }).click();
	await sidebarThread(page, title).click();
}

async function typeInItem(page: Page, body: string) {
	const text = page.locator('.pane-col .cm-content');
	await expect(text).toContainText(body);
	await settled(page);
	if (isPhone()) await enterDocumentEdit(page);
	await text.locator('.cm-line').filter({ hasText: body }).first().click();
	await page.keyboard.press('End');
	await page.keyboard.type(TYPED);
	await expect(text).toContainText(TYPED.trim());
}

/** A chat with its own file open, and an item whose document it doesn't have open. */
async function chatWithItem(page: Page, request: APIRequestContext, name: string) {
	const title = `${name}-${Date.now()}`;
	const threadId = await createThread(request, title);
	const own = await createDocument(request, threadId, `${title}-volunteer-route-notes.md`);
	// In a folder of its own, so a test can refuse writes to it alone.
	mkdirSync(path.join(path.dirname(own.docPath), title));
	const item = await createDocument(request, threadId, `${title}/${title}-plan.md`);
	raiseAsk(threadId, item.artifactId, `Check ${name}`);
	await page.addInitScript(([id, tab]) => {
		localStorage.setItem('corsia:artifactWorkspace:v1', JSON.stringify({
			threads: { [id as string]: { tabs: [tab], activeTabId: 'own', visible: true, activeSurface: 'artifact' } }, splitWidth: null,
		}));
	}, [threadId, { kind: 'document', instanceId: 'own', artifactId: own.artifactId, path: own.docPath, title: own.name, threadId: null, loadedRevision: null, latestRevision: null, status: 'ready' }] as const);
	return { title, own, item };
}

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

test('a save that fails says which document it was over the next item, and the text waits in its chat', async ({ page, request }, info) => {
	page.setDefaultTimeout(15_000);
	await page.setViewportSize(isPhone() ? { width: 393, height: 852 } : { width: 1440, height: 900 });
	const { title, item } = await chatWithItem(page, request, 'uniform');
	const other = await createThread(request, `other-${Date.now()}`);
	const next = await createDocument(request, other, `next-${Date.now()}.md`);
	raiseAsk(other, next.artifactId, 'Check next');
	await loginByUrl(page);
	await openActivity(page);
	await row(page, 'Check uniform').click();
	await expect(page.locator('.pane-col .cm-content')).toContainText(item.body);
	const folder = path.dirname(item.docPath);
	const refuse = (on: boolean) => { chmodSync(item.docPath, on ? 0o444 : 0o644); chmodSync(folder, on ? 0o555 : 0o755); };
	refuse(true);
	try {
		await typeInItem(page, item.body);
		await backToList(page);
		await row(page, 'Check next').click();
		const notice = page.locator('.toast--error');
		await expect(notice).toContainText(path.basename(item.docPath));
		await expect(page.locator('.pane-col .cm-content')).toContainText(next.body);
		await page.screenshot({ path: path.join(process.env.ACTIVITY_OUT ?? info.outputDir, `failed-${isPhone() ? 393 : 1440}-next-item.png`), animations: 'disabled' });
		await page.waitForTimeout(4000);
		await expect(notice, 'it stays long enough to read').toContainText(path.basename(item.docPath));
		await openChat(page, title);
		await expect(page.locator('.leaf-col .cm-content')).toContainText(TYPED.trim());
	} finally {
		refuse(false);
	}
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
