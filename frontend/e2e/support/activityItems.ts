import { mkdirSync } from 'node:fs';
import path from 'node:path';
import type { APIRequestContext, Page } from '@playwright/test';
import { test, expect } from './test';
import { createThread, sidebarThread } from './corsia';
import { createDocument } from './documentOpen';
import { enterDocumentEdit } from './documentReading';
import { raiseAsk } from './reviewAsk';
import { settled } from './reviewFixtures';

export const TYPED = ' Typed on the way out.';

export const isPhone = () => test.info().project.name === 'chromium-mobile';
export const row = (page: Page, text: string) => page.locator('[data-activity-row]').filter({ hasText: text });

export async function openActivity(page: Page) {
	if (isPhone()) await page.getByRole('button', { name: 'Toggle sidebar' }).click();
	await page.getByRole('navigation', { name: 'Global' }).getByRole('button', { name: 'Activity' }).click();
}

/** From an item to the list on a phone; at a desk the list is already beside it. */
export async function backToList(page: Page) {
	if (isPhone()) await page.locator('main').getByRole('button', { name: /^Your tasks|^Notifications/ }).click();
}

export async function openChat(page: Page, title: string) {
	await backToList(page);
	if (isPhone()) await page.getByRole('button', { name: 'Toggle sidebar' }).click();
	await sidebarThread(page, title).click();
}

export async function typeInItem(page: Page, body: string) {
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
export async function chatWithItem(page: Page, request: APIRequestContext, name: string) {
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
