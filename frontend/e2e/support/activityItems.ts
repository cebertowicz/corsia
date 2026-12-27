import { chmodSync, mkdirSync } from 'node:fs';
import path from 'node:path';
import type { APIRequestContext, Page } from '@playwright/test';
import { test, expect } from './test';
import { createThread, sidebarThread } from './corsia';
import { createDocument, type TestDocument } from './documentOpen';
import { enterDocumentEdit } from './documentReading';
import { raiseAsk } from './reviewAsk';
import { settled } from './reviewFixtures';

export const TYPED = ' Typed on the way out.';

export const isPhone = () => test.info().project.name === 'chromium-mobile';
export const size = () => (isPhone() ? { width: 393, height: 852 } : { width: 1440, height: 900 });
export const line = (page: Page) => page.locator('.status-notices .notice.unsaved:not(.leaving)');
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
		const key = 'corsia:artifactWorkspace:v1';
		localStorage.setItem(key, JSON.stringify({
			threads: { ...JSON.parse(localStorage.getItem(key) ?? '{}').threads, [id as string]: { tabs: [tab], activeTabId: 'own', visible: true, activeSurface: 'artifact' } }, splitWidth: null,
		}));
	}, [threadId, { kind: 'document', instanceId: 'own', artifactId: own.artifactId, path: own.docPath, title: own.name, threadId: null, loadedRevision: null, latestRevision: null, status: 'ready' }] as const);
	return { title, own, item };
}

/** Another chat's item, to go on to. */
export async function nextItem(page: Page, request: APIRequestContext, name: string) {
	const thread = await createThread(request, `${name}-${Date.now()}`);
	const doc = await createDocument(request, thread, `${name}-${Date.now()}.md`);
	raiseAsk(thread, doc.artifactId, `Check ${name}`);
	return doc;
}

const refused = new Set<TestDocument>();
/** While on, the server can't write this document. Its folder holds nothing else. */
export function refuse(doc: TestDocument, on: boolean) {
	chmodSync(path.dirname(doc.docPath), on ? 0o555 : 0o755);
	chmodSync(doc.docPath, on ? 0o444 : 0o644);
	if (on) refused.add(doc); else refused.delete(doc);
}
/** After each test, so its folder can be removed. */
export const allowSaves = () => { for (const doc of [...refused]) refuse(doc, false); };
