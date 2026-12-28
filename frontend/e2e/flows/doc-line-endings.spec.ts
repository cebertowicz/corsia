import { mkdirSync, readFileSync } from 'node:fs';
import path from 'node:path';
import { expect, type Page } from '@playwright/test';
import { test } from '../support/test';
import { createThread, loginByUrl, TEST_TOKEN } from '../support/corsia';
import { enterDocumentEdit } from '../support/documentReading';
import { createComment, editorText, openLiveDocument, seedLiveDocument } from '../support/liveDocument';

/**
 * A file keeps the line endings it came with. The editor shows every line break the same way, so what is checked here is the
 * file on disk: opening writes nothing, and an edit changes the line it was made on and no other byte.
 */

const LINES = Array.from({ length: 40 }, (_, n) => `Line ${String(n + 1).padStart(2, '0')} holds some words`);
LINES[33] = 'Line 34 holds the quoted words and more';
/** Every line but the first ends as Windows writes it, or every third one does not. */
const BODIES = {
	'every line Windows': LINES.map((line) => `${line}\r\n`).join(''),
	'some lines Windows': LINES.map((line, n) => line + (n % 3 === 1 ? '\n' : '\r\n')).join(''),
	'every line ordinary': LINES.map((line) => `${line}\n`).join(''),
};
const onDisk = (file: string) => readFileSync(file, 'utf8');
const line = (page: Page, text: string) => page.locator('.cm-line').filter({ hasText: text }).first();

/** Puts the caret at the end of a drawn line, as a click or a tap there and End do. */
async function caretAtEnd(page: Page, text: string) {
	const target = line(page, text);
	await target.scrollIntoViewIfNeeded();
	if ((page.viewportSize()?.width ?? 0) <= 768) await target.tap(); else await target.click();
	await page.keyboard.press('End');
}

for (const [name, body] of Object.entries(BODIES)) {
	test(`a live document with ${name}: edits and a comment land where they are seen, and no other line changes`, async ({ page, request }) => {
		const doc = await seedLiveDocument(request, 'line-endings', body);
		expect(onDisk(doc.docPath), 'setup: the file holds its endings').toBe(body);
		await createComment(request, doc, 'the quoted words', 'About these words');
		await openLiveDocument(page, doc, LINES.slice(0, 3).join('\n'));
		expect(await editorText(page)).toBe(`${LINES.join('\n')}\n`);

		await line(page, 'Line 34').scrollIntoViewIfNeeded();
		await expect(page.locator('.cm-comment-anchor').first(), 'the comment is drawn on its own words').toHaveText('the quoted words');
		expect(onDisk(doc.docPath), 'opening writes nothing').toBe(body);

		await enterDocumentEdit(page);
		await caretAtEnd(page, 'Line 30');
		await page.keyboard.type(' typedX');
		await page.keyboard.press('Backspace');
		await expect(line(page, 'Line 30')).toHaveText(`${LINES[29]} typed`);
		await expect.poll(() => onDisk(doc.docPath), { message: 'only line 30 changed on disk', timeout: 20_000 }).toBe(body.replace(LINES[29], `${LINES[29]} typed`));

		// The editor picks its undo key from the page's platform, and an emulated phone is not a Mac even when it runs on one.
		const mac = await page.evaluate(() => /Mac/.test(navigator.platform));
		await page.keyboard.press(mac ? 'Meta+z' : 'Control+z');
		await expect.poll(() => onDisk(doc.docPath), { message: 'undo puts back every byte', timeout: 20_000 }).toBe(body);
	});
}

test('a file without live editing keeps its Windows endings when opened, and through an edit', async ({ page, request }) => {
	const body = BODIES['every line Windows'], title = `line-endings-plain-${Date.now()}`;
	const threadId = await createThread(request, title);
	const params = { token: TEST_TOKEN };
	const tree = await request.get('/api/files/tree', { params });
	const workspace = (await tree.json()).roots.find((root: { kind: string }) => root.kind === 'workspace').path as string;
	// A document in a skill's evals folder is guidance by its path, so it opens without live editing.
	const folder = path.join(workspace, '.threads', threadId, 'skills', title, 'evals'), docPath = path.join(folder, 'notes.md');
	mkdirSync(folder, { recursive: true });
	const seeded = await request.put('/api/files/content', { params, data: { path: docPath, text: body, thread_id: threadId, create: true } });
	expect(seeded.ok(), await seeded.text()).toBeTruthy();
	const artifactId = (await seeded.json()).artifact.id as string;
	const saves: string[] = [];
	page.on('request', (sent) => { if (sent.method() === 'PUT' && sent.url().includes('/api/files/content')) saves.push(sent.url()); });
	await page.addInitScript((tab) => localStorage.setItem('corsia:artifactWorkspace:v1', JSON.stringify({
		threads: { [tab.threadId]: { tabs: [{ instanceId: 'plain-tab', artifactId: tab.artifactId, path: tab.docPath, title: 'notes.md', loadedRevision: null, latestRevision: null, status: 'loading' }], activeTabId: 'plain-tab', visible: true, activeSurface: 'artifact' } },
		splitWidth: null,
	})), { threadId, artifactId, docPath });
	await loginByUrl(page, { waitForComposer: false });
	if ((page.viewportSize()?.width ?? 0) <= 768) await page.getByRole('button', { name: 'Toggle sidebar' }).click();
	await page.getByText(title, { exact: true }).first().click();
	await expect(line(page, 'Line 01')).toBeVisible();

	// An unasked save starts 700 ms after the text changes, so three seconds is long enough to have seen one.
	await page.waitForTimeout(3_000);
	expect(saves, 'opening the file saves nothing').toEqual([]);
	expect(onDisk(docPath)).toBe(body);

	await enterDocumentEdit(page);
	await caretAtEnd(page, 'Line 05');
	await page.keyboard.type(' typed');
	await expect.poll(() => onDisk(docPath), { message: 'only line 5 changed on disk', timeout: 20_000 }).toBe(body.replace(LINES[4], `${LINES[4]} typed`));
});
