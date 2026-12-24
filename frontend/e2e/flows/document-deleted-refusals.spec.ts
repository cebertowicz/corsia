import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { test, expect } from '../support/test';
import type { Page } from '@playwright/test';
import { createThread } from '../support/corsia';
import { chooseThread, openSuggestionDocument, setEvidenceViewport } from '../support/docSuggestions';
import { openLiveDocument, seedLiveDocument, typeAtDocumentEnd } from '../support/liveDocument';
import { enterDocumentEdit } from '../support/documentReading';
import { expectCommentsShown, openComments, showAllThreads } from '../support/commentDrawer';
import { backToChat } from '../support/documentBar';

const original = '# Proof\n\nThe original sentence is here.\n';
const guidance = (ownerId: string, workspace: string) => {
	const relative = path.join('.threads', ownerId, 'skills', 'wording-proof', 'evals', 'note.md');
	fs.mkdirSync(path.dirname(path.join(workspace, relative)), { recursive: true });
	execFileSync('git', ['init', '-q', workspace]);
	return relative;
};

test('save after deletion keeps typed text and explains the refusal', async ({ page, request }, info) => {
	const doc = await openSuggestionDocument(page, request, original, [], { placeAt: guidance });
	fs.unlinkSync(doc.docPath);
	// A touch opening is Reading; press Edit before the first keystroke.
	await enterDocumentEdit(page);
	await doc.editor.click();
	await page.keyboard.press('ControlOrMeta+End');
	await page.keyboard.type('\nUnsaved writing.');
	await expect(doc.editor).toContainText('Unsaved writing.');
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

/** Goes to another chat. A phone's document covers the chat and its sidebar button, so there the person presses Back first. */
async function leaveFor(page: Page, chat: string) {
	if (onPhone(page)) await backToChat(page).click();
	await chooseThread(page, chat);
	await expect(page.locator('.cm-content')).toHaveCount(0);
}

/** Comes back to the document's chat. On a phone the document was put away on leaving, so it is opened again from the panel. */
async function returnTo(page: Page, chat: string, fileName: string) {
	await chooseThread(page, chat);
	if (!onPhone(page)) return;
	await page.getByRole('button', { name: 'Toggle panel' }).click();
	await page.getByRole('button', { name: new RegExp(fileName.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')) }).first().click();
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
	await leaveFor(page, doc.reviewerTitle);
	await returnTo(page, doc.ownerTitle, path.basename(doc.docPath));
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
	await leaveFor(page, other);
	await returnTo(page, document.title, document.fileName);
	await expect(editor).toContainText('The original sentence is here.');
	await expect(notice).toBeVisible({ timeout: 20_000 });
	await page.screenshot({ path: info.outputPath('live-after-return.png') });
});
