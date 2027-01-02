import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { test, expect } from '../support/test';
import type { Page } from '@playwright/test';
import { createThread, loginByUrl } from '../support/corsia';
import { chooseThread, openSuggestionDocument, setEvidenceViewport } from '../support/docSuggestions';
import { openLiveDocument, seedLiveDocument, typeAtDocumentEnd } from '../support/liveDocument';
import { enterDocumentEdit } from '../support/documentReading';
import { openFilesButton } from '../support/documentBar';
import { expectCommentsShown, openComments, showAllThreads } from '../support/commentDrawer';
import { openDocument, openImage, overlay, seedImageDocument } from '../support/docImageComments';

const original = '# Proof\n\nThe original sentence is here.\n';
const guidance = (ownerId: string, workspace: string) => {
	const relative = path.join('.threads', ownerId, 'skills', 'wording-proof', 'evals', 'note.md');
	fs.mkdirSync(path.dirname(path.join(workspace, relative)), { recursive: true });
	execFileSync('git', ['init', '-q', workspace]);
	return relative;
};

test('save after deletion keeps typed text and explains the refusal', async ({ page, request }, info) => {
	const doc = await openSuggestionDocument(page, request, original, [], { placeAt: guidance });
	// With nothing typed yet, the tab's own check that its file exists would put the document away; hold it until there is text.
	await page.route('**/api/files/revision*', (route) => route.abort());
	fs.unlinkSync(doc.docPath);
	// A touch opening is Reading; press Edit before the first keystroke.
	await enterDocumentEdit(page);
	await doc.editor.click();
	await page.keyboard.press('ControlOrMeta+End');
	await page.keyboard.type('\nUnsaved writing.');
	await expect(doc.editor).toContainText('Unsaved writing.');
	await page.unroute('**/api/files/revision*');
	const status = page.locator('.save-error[role="alert"]');
	await expect(status).toHaveText('Couldn’t save because this document was deleted. Your text stays here until you close it, so copy it to keep it.');
	await expect(status).toBeVisible();
	await page.screenshot({ path: info.outputPath('missing-save.png') });
});

test('a live document says plainly that its file was deleted, with no path or system error', async ({ page, request }, info) => {
	await setEvidenceViewport(page, info);
	const doc = await openSuggestionDocument(page, request, original, []);
	const bar = page.locator('.live-line, .live-block').filter({ hasText: 'deleted' });
	// A phone opens the document for reading; Edit turns typing on.
	if (info.project.name.includes('mobile')) await enterDocumentEdit(page);
	await doc.editor.click();
	await expect(doc.editor).toHaveAttribute('contenteditable', 'true');
	fs.unlinkSync(doc.docPath);
	await page.keyboard.press('ControlOrMeta+End');
	await page.keyboard.type('\nUnsaved writing.');
	await expect(bar.filter({ hasText: 'Couldn’t save because this document was deleted. Your text stays here until you close it, so copy it to keep it.' })).toBeVisible();
	await expect(doc.editor).toContainText('Unsaved writing.');
	await page.screenshot({ path: info.outputPath('missing-live-save.png') });
	const shown = await page.locator('body').innerText();
	expect(shown).not.toContain('Errno');
	expect(shown).not.toContain(doc.docPath);
	expect(shown).not.toContain('Not saved to the file:');
	// The file-is-gone notice can show just before this refusal; the two read apart.
	expect(shown).not.toContain('.Couldn');
});

test('a deleted file refusal disables Accept and leaves Reject available', async ({ page, request }, info) => {
	const doc = await openSuggestionDocument(page, request, original, [
		{ quote: 'original sentence', replacement: 'accepted sentence', body: 'Apply this change.' },
	], { placeAt: guidance });
	await openComments(page, /^1 comment\b/);
	await expectCommentsShown(doc.drawer);
	await showAllThreads(doc.drawer);
	// With nothing typed, the tab's own check that its file exists would put the document away before Accept is pressed.
	await page.route('**/api/files/revision*', (route) => route.abort());
	fs.unlinkSync(doc.docPath);
	await doc.accept(doc.ids[0]).click();
	await expect(doc.row(doc.ids[0]).getByRole('alert')).toHaveText('This document is deleted, so nothing changed.');
	await expect(doc.accept(doc.ids[0])).toBeDisabled();
	await expect(doc.reject(doc.ids[0])).toBeEnabled();
	await expect(doc.row(doc.ids[0]).getByText("The text this suggestion replaces isn't in the document.")).toHaveCount(0);
	await expect(doc.row(doc.ids[0])).not.toContainText('Text changed');
	await expect(doc.row(doc.ids[0]).getByRole('button', { name: 'Show comment: document deleted' })).toContainText('Document deleted');
	await page.screenshot({ path: info.outputPath('missing-suggestion.png') });
});

test('a stale suggestion disables Accept and leaves Reject available', async ({ page, request }, info) => {
	const doc = await openSuggestionDocument(page, request, original, [
		{ quote: 'original sentence', replacement: 'accepted sentence', body: 'Apply this change.' },
	], { placeAt: guidance });
	await openComments(page, /^1 comment\b/);
	await expectCommentsShown(doc.drawer);
	await showAllThreads(doc.drawer);
	fs.writeFileSync(doc.docPath, '# Proof\n\nThe changed wording is here.\n');
	await doc.accept(doc.ids[0]).click();
	await expect(doc.accept(doc.ids[0])).toBeDisabled();
	await expect(doc.reject(doc.ids[0])).toBeEnabled();
	await expect(doc.row(doc.ids[0]).getByText("The text this suggestion replaces isn't in the document.")).toBeVisible();
	await page.screenshot({ path: info.outputPath('stale-suggestion.png') });
});

/** Brings the window to the front, which checks every open tab, and waits for the server to answer that the file is gone. */
async function checkFindsFileGone(page: Page) {
	const answer = page.waitForResponse(async (response) => new URL(response.url()).pathname === '/api/files/revision'
		&& response.ok() && (await response.json()).exists === false);
	await page.evaluate(() => window.dispatchEvent(new Event('focus')));
	await answer;
	// The answer is applied right after it arrives; two painted frames later the pane shows what it did.
	await page.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
}

const onPhone = (page: Page) => (page.viewportSize()?.width ?? 0) <= 768;

/** Goes to another chat and comes back, where the document's tab is still open beside the chat. */
async function leaveAndReturn(page: Page, other: string, chat: string) {
	await chooseThread(page, other);
	await expect(page.locator('.cm-content')).toHaveCount(0);
	await chooseThread(page, chat);
}

test('refused typing stays on screen after a check finds the file gone, and after leaving the chat and returning', async ({ page, request }, info) => {
	const doc = await openSuggestionDocument(page, request, original, [], { placeAt: guidance });
	fs.unlinkSync(doc.docPath);
	await typeAtDocumentEnd(page, ' Unsaved writing.');
	const refusal = page.locator('.save-error[role="alert"]');
	await expect(refusal).toContainText('Your text stays here until you close it');
	await checkFindsFileGone(page);
	await expect(doc.editor).toContainText('Unsaved writing.');
	await expect(refusal).toBeVisible();
	await page.screenshot({ path: info.outputPath('refused-after-check.png') });
	// A phone reopens a document from the chat's file list, which drops a deleted file once the server notices (#4814).
	if (onPhone(page)) return;
	await leaveAndReturn(page, doc.reviewerTitle, doc.ownerTitle);
	await expect(doc.editor).toContainText('Unsaved writing.');
	await expect(refusal).toContainText('Your text stays here until you close it');
	await page.screenshot({ path: info.outputPath('refused-after-return.png') });
});

test('an open live document stays on screen after a check finds its file gone, and after leaving the chat and returning', async ({ page, request }, info) => {
	const other = `live-gone-other-${Date.now()}`;
	await createThread(request, other);
	const document = await seedLiveDocument(request, 'gone', original);
	await openLiveDocument(page, document);
	const editor = page.locator('.cm-content');
	const notice = page.getByText('This document was deleted or moved outside CORSIA. Your text stays here until you close it.');
	fs.unlinkSync(document.docPath);
	await expect(notice).toBeVisible({ timeout: 20_000 });
	await checkFindsFileGone(page);
	await expect(editor).toContainText('The original sentence is here.');
	await expect(notice).toBeVisible();
	await page.screenshot({ path: info.outputPath('live-after-check.png') });
	if (onPhone(page)) return; // As above.
	await leaveAndReturn(page, other, document.title);
	await expect(editor).toContainText('The original sentence is here.');
	await expect(notice).toBeVisible({ timeout: 20_000 });
	await page.screenshot({ path: info.outputPath('live-after-return.png') });
});

test('a tab whose file is reported gone while its text is still loading settles, and stops asking', async ({ page, request }, info) => {
	const doc = await openSuggestionDocument(page, request, original, [], { placeAt: guidance });
	let reads = 0;
	let checks = 0;
	await page.route('**/api/files/revision*', async (route) => {
		checks += 1;
		const response = await route.fetch();
		await route.fulfill({ response, json: { ...await response.json(), exists: false, revision: null } });
	});
	// The text arrives after the check has put the document away.
	await page.route('**/api/files/content*', async (route) => {
		reads += 1;
		const response = await route.fetch();
		await new Promise((done) => setTimeout(done, 400));
		await route.fulfill({ response });
	});
	const gone = page.getByText(`${path.basename(doc.docPath)} is unavailable.`);
	for (let open = 1; open <= 3; open += 1) {
		reads = 0;
		checks = 0;
		await loginByUrl(page);
		await chooseThread(page, doc.ownerTitle);
		await expect(gone).toBeVisible();
		// Long enough for the held text to arrive several times over.
		for (let look = 0; look < 10; look += 1) {
			await page.waitForTimeout(200);
			await expect(gone, `open ${open}, look ${look}`).toBeVisible({ timeout: 1 });
		}
		expect(reads, `text reads in open ${open}`).toBeLessThanOrEqual(2);
		expect(checks, `file checks in open ${open}`).toBeLessThanOrEqual(5);
	}
	await page.screenshot({ path: info.outputPath('settled-unavailable.png') });
	await page.unrouteAll({ behavior: 'ignoreErrors' });
});

/** Where the person closes a document: its tab's own button, or on a phone the list of open files. */
async function closeButton(page: Page, fileName: string) {
	if (!onPhone(page)) return page.getByRole('button', { name: `Close ${fileName}` });
	await openFilesButton(page).click();
	return page.getByRole('dialog', { name: 'Open side panel items' }).getByRole('button', { name: `Close ${fileName}` });
}

/** The refusal is up: give the person time to read it, then close, as it says they can. */
async function closesOnceRead(page: Page, fileName: string) {
	await page.waitForTimeout(1_600);
	await (await closeButton(page, fileName)).click();
	await expect(page.locator('.cm-content')).toHaveCount(0);
	await expect(page.getByText('Unsaved writing.')).toHaveCount(0);
}

test('a document whose file was deleted closes once its refusal has been read, and not on a double press', async ({ page, request }, info) => {
	const doc = await openSuggestionDocument(page, request, original, [], { placeAt: guidance });
	const fileName = path.basename(doc.docPath);
	const refusal = page.locator('.save-error[role="alert"]');
	fs.unlinkSync(doc.docPath);
	await typeAtDocumentEnd(page, ' Unsaved writing.');
	// Pressed before the save has said anything: the text stays, and so does the reason.
	if (onPhone(page)) await (await closeButton(page, fileName)).click();
	else await (await closeButton(page, fileName)).dblclick();
	await expect(refusal).toContainText('Your text stays here until you close it');
	await expect(doc.editor).toContainText('Unsaved writing.');
	await page.screenshot({ path: info.outputPath('held-close.png') });
	await page.waitForTimeout(1_600);
	await (await closeButton(page, fileName)).click();
	await expect(doc.editor).toHaveCount(0);
	await page.screenshot({ path: info.outputPath('closed.png') });
});

test('a document whose deletion was already on screen closes from its tab', async ({ page, request }) => {
	const doc = await openSuggestionDocument(page, request, original, [], { placeAt: guidance });
	const refusal = page.locator('.save-error[role="alert"]');
	fs.unlinkSync(doc.docPath);
	await typeAtDocumentEnd(page, ' Unsaved writing.');
	await expect(refusal).toContainText('Your text stays here until you close it');
	await closesOnceRead(page, path.basename(doc.docPath));
});

test('a live document whose file was deleted closes once its refusal has been read', async ({ page, request }) => {
	const document = await seedLiveDocument(request, 'gone-close', original);
	await openLiveDocument(page, document);
	fs.unlinkSync(document.docPath);
	await typeAtDocumentEnd(page, ' Unsaved writing.');
	const refusal = page.locator('.live-line, .live-block').filter({ hasText: 'Couldn’t save because this document was deleted.' });
	await expect(refusal).toBeVisible();
	await closesOnceRead(page, document.fileName);
});

test('a refusal behind an open image is not read: the close puts the image away and shows it first', async ({ page, request }) => {
	test.skip(onPhone(page), 'On a phone the image covers the list of open files too.');
	const seeded = await seedImageDocument(page, request, 'gone-behind-image', null);
	const docPath = path.join(path.dirname(path.dirname(seeded.imagePath)), 'walkthrough.md');
	await openDocument(page, seeded, page.viewportSize()!.width);
	fs.unlinkSync(docPath);
	// The middle of this document is its image, and a click there opens the viewer; click a line of text to type.
	await page.locator('.cm-line').filter({ hasText: 'Paragraph 1:' }).click();
	await page.keyboard.press('ControlOrMeta+End');
	await page.keyboard.type(' Unsaved writing.');
	await expect(page.locator('.cm-content')).toContainText('Unsaved writing.');
	await openImage(page);
	const refusal = page.locator('.save-error, .live-block').filter({ hasText: 'Your text stays here until you close it' });
	await expect(refusal).toBeAttached();
	await expect(refusal).toBeHidden();
	await page.waitForTimeout(3_000);
	await (await closeButton(page, 'walkthrough.md')).click();
	await expect(overlay(page)).toHaveCount(0);
	await expect(page.locator('.cm-content')).toContainText('Unsaved writing.');
	await expect(refusal).toBeInViewport();
	await closesOnceRead(page, 'walkthrough.md');
});

test('a deleted document whose file is back saves and closes', async ({ page, request }) => {
	const doc = await openSuggestionDocument(page, request, original, [], { placeAt: guidance });
	fs.unlinkSync(doc.docPath);
	await typeAtDocumentEnd(page, ' Unsaved writing.');
	await expect(page.locator('.save-error[role="alert"]')).toContainText('Your text stays here until you close it');
	fs.writeFileSync(doc.docPath, original);
	await (await closeButton(page, path.basename(doc.docPath))).click();
	await expect(doc.editor).toHaveCount(0);
	expect(fs.readFileSync(doc.docPath, 'utf8')).toContain('Unsaved writing.');
});
