import { writeFileSync } from 'node:fs';
import { test } from '../support/test';
import { expect, type Page } from '@playwright/test';
import { createSession } from '../support/corsia';
import { openLiveDocument, seedLiveDocument, serverText, typeAtDocumentEnd } from '../support/liveDocument';

/**
 * A program other than CORSIA's own tools (a shell command, git, another editor) writes the file of a document a
 * person has open and is reading. The open view shows the new text without any action from them, and a later edit
 * made in that view keeps the outside change instead of overwriting it. Only a document the person can see is kept
current: one out of view (another thread on screen, or the window hidden) gets nothing until it is looked at again,
and then shows the file as it is now.
 */

/** Counts the server's document updates for one artifact, so a test can tell nothing was sent while it was out of view. */
function countUpdates(page: Page, artifactId: string): () => number {
	let count = 0;
	page.on('websocket', socket => socket.on('framereceived', frame => {
		try {
			const message = JSON.parse(String(frame.payload)) as { type?: string; artifact_id?: string };
			if (message.type === 'doc_update' && message.artifact_id === artifactId) count += 1;
		} catch { /* not a JSON frame */ }
	}));
	return () => count;
}

async function setPageShown(page: Page, shown: boolean): Promise<void> {
	await page.evaluate(value => {
		Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => (value ? 'visible' : 'hidden') });
		document.dispatchEvent(new Event('visibilitychange'));
	}, shown);
}

test.beforeEach(({}, info) => { test.skip(info.project.name !== 'chromium-desktop'); });

test('@open-view-outside-write an open live document shows a change written to its file from outside CORSIA', async ({ browser, request }) => {
	test.setTimeout(120_000);
	const stamp = `${Date.now()}`;
	const body = `# Outside write ${stamp}\n\nfirst line as opened\n`;
	const document = await seedLiveDocument(request, `outside-${stamp}`, body);
	const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
	try {
		const page = await context.newPage();
		await openLiveDocument(page, document);
		const outsideLine = `line written by a shell ${stamp}`;
		writeFileSync(document.docPath, `${body}\n${outsideLine}\n`);
		// The person stays on the page: no reload, no focus change, no edit.
		await expect(page.locator('.cm-content')).toContainText(outsideLine, { timeout: 10_000 });
	} finally {
		await context.close();
	}
});

test('@open-view-outside-write an edit in an open live document keeps a change written to its file from outside CORSIA', async ({ browser, request }) => {
	test.setTimeout(120_000);
	const stamp = `${Date.now()}`;
	const body = `# Outside then edit ${stamp}\n\nfirst line as opened\n`;
	const document = await seedLiveDocument(request, `outside-edit-${stamp}`, body);
	const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
	try {
		const page = await context.newPage();
		await openLiveDocument(page, document);
		const outsideLine = `line written by a shell ${stamp}`;
		writeFileSync(document.docPath, `${body}\n${outsideLine}\n`);
		const typed = ` typed in the open view ${stamp}`;
		await typeAtDocumentEnd(page, typed);
		await expect.poll(() => serverText(request, document), { timeout: 20_000 }).toContain(typed.trim());
		expect(await serverText(request, document)).toContain(outsideLine);
		await expect(page.locator('.cm-content')).toContainText(outsideLine, { timeout: 10_000 });
	} finally {
		await context.close();
	}
});

test('@open-view-outside-write a document in another thread is not kept current, and catches up when its thread is shown again', async ({ browser, request }) => {
	test.setTimeout(120_000);
	const stamp = `${Date.now()}`;
	const body = `# Out of view ${stamp}\n\nfirst line as opened\n`;
	const document = await seedLiveDocument(request, `out-of-view-${stamp}`, body);
	const otherTitle = `other-thread-${stamp}`;
	await createSession(request, otherTitle);
	const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
	try {
		const page = await context.newPage();
		const updates = countUpdates(page, document.artifactId);
		await openLiveDocument(page, document);
		await page.getByText(otherTitle, { exact: true }).first().click();
		await expect(page.locator('.cm-content')).toHaveCount(0);
		const before = updates();
		const outsideLine = `line written while out of view ${stamp}`;
		writeFileSync(document.docPath, `${body}\n${outsideLine}\n`);
		// Well past the one-second watch: nothing reaches a document nobody is looking at.
		await page.waitForTimeout(3_000);
		expect(updates()).toBe(before);
		await page.getByText(document.title, { exact: true }).first().click();
		await expect(page.locator('.cm-content')).toContainText(outsideLine, { timeout: 10_000 });
	} finally {
		await context.close();
	}
});

test('@open-view-outside-write a document in a hidden window catches up when the window is shown again', async ({ browser, request }) => {
	test.setTimeout(120_000);
	const stamp = `${Date.now()}`;
	const body = `# Hidden window ${stamp}\n\nfirst line as opened\n`;
	const document = await seedLiveDocument(request, `hidden-${stamp}`, body);
	const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
	try {
		const page = await context.newPage();
		const updates = countUpdates(page, document.artifactId);
		await openLiveDocument(page, document);
		await setPageShown(page, false);
		const before = updates();
		const outsideLine = `line written while hidden ${stamp}`;
		writeFileSync(document.docPath, `${body}\n${outsideLine}\n`);
		await page.waitForTimeout(3_000);
		expect(updates()).toBe(before);
		await setPageShown(page, true);
		await expect(page.locator('.cm-content')).toContainText(outsideLine, { timeout: 10_000 });
	} finally {
		await context.close();
	}
});
