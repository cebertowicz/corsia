import fs from 'node:fs';
import { test } from '../support/test';
import { expect } from '@playwright/test';
import { createComment, openLiveDocument, seedLiveDocument } from '../support/liveDocument';
import { storedComments } from '../support/liveCommentProof';

test.use({ seedPerTest: true });

/**
 * A write outside the file tools (a shell command, an editor) replaces the sentence a comment is on with a different
 * sentence that shares a few words and letters. The comment must read as text gone (orphaned); it must never move onto
 * the neighbouring words. This is the control with the page closed (no live session at all), where a stored comment is
 * re-anchored against the new file. The second test is the same write with the page open (a live session): the stored
 * comment and the highlight the page draws must both read as text gone.
 */

const QUOTE = 'The lamp is yours now.';
const bodyOf = (stamp: string) => `# Disk ${stamp}\n\nlead ${stamp}\n\nRow one stays. ${QUOTE} When the day ends, the lamp goes out.\n\ntail ${stamp}\n`;
const rewrittenOf = (stamp: string) => bodyOf(stamp).replace(`stays. ${QUOTE}`, 'stays, and you now hold the lamp.');

test.beforeEach(({}, info) => { test.skip(info.project.name !== 'chromium-desktop', 'Server behavior; one layout is enough.'); });

test('@surface:live-document a sentence reworded away by a write outside the file tools reads as text gone, page closed (no live session)', async ({ request }) => {
	test.setTimeout(120_000);
	const stamp = `${Date.now()}`;
	const document = await seedLiveDocument(request, `disk-closed-${stamp}`, bodyOf(stamp));
	await createComment(request, document, QUOTE, `comment ${stamp}`);
	fs.writeFileSync(document.docPath, rewrittenOf(stamp));
	await expect.poll(async () => (await storedComments(request, document)).length).toBe(1);
	await new Promise(resolve => setTimeout(resolve, 3_000));
	const [comment] = await storedComments(request, document);
	expect(comment.orphaned === true, `stored ${JSON.stringify(comment)}`).toBe(true);
});

test('@surface:live-document a sentence reworded away by a write outside the file tools reads as text gone, page open (live session)', async ({ browser, request }, testInfo) => {
	test.setTimeout(150_000);
	const stamp = `${Date.now()}`;
	const document = await seedLiveDocument(request, `disk-open-${stamp}`, bodyOf(stamp));
	await createComment(request, document, QUOTE, `comment ${stamp}`);
	const context = await browser.newContext({ viewport: { width: 1280, height: 960 } });
	const page = await context.newPage();
	try {
		await openLiveDocument(page, document, `lead ${stamp}`);
		const anchor = page.locator('.cm-comment-anchor');
		await expect(anchor.filter({ hasText: 'lamp is yours' })).toHaveCount(1, { timeout: 15_000 });
		fs.writeFileSync(document.docPath, rewrittenOf(stamp));
		await expect(page.locator('.cm-content')).toContainText('and you now hold the lamp', { timeout: 20_000 });
		// Wait for the stored comment to settle, then read what the page draws.
		await expect.poll(async () => (await storedComments(request, document))[0]?.orphaned === true, { timeout: 20_000, message: 'stored comment never read as text gone' }).toBe(true);
		await page.waitForTimeout(2_000);
		await page.screenshot({ path: process.env.REPLAY_DIR ? `${process.env.REPLAY_DIR}/frame-lamp-open-1280.png` : testInfo.outputPath('lamp-open-1280.png'), animations: 'disabled' });
		const drawn = await anchor.allTextContents();
		expect(drawn.join('|'), `the page still draws a highlight on the new words: ${JSON.stringify(drawn)}`).toBe('');
	} finally { await context.close(); }
});
