import { test } from '../support/test';
import { expect, type APIRequestContext, type Browser, type Page } from '@playwright/test';
import { createSession, loginByUrl, sendChatMessage } from '../support/corsia';
import { openLiveDocument, serverText, type LiveDocument } from '../support/liveDocument';
import { observeCreates, storedComments, submitButton } from '../support/liveCommentProof';
import { agentCreatesSharedDocument, demoteAgent } from '../support/sharedLiveDocument';
import { readMockCallCount, seedMockResponses } from '../support/mock';

test.use({ seedPerTest: true });

/**
 * A comment never lands on words its author did not select. The person selects the tail of a line and starts a
 * comment; the agent then rewrites that whole line with a different sentence that happens to share a few letters
 * (a real edit_file on the shared document, nothing injected). Posting must either be refused ("the text you
 * selected changed") or be stored as text gone; it must never be stored on the agent's new words.
 */

const promoted: string[] = [];
const placeholder = 'Comment, or @ to tag an agent';

test.beforeEach(({}, info) => { test.skip(info.project.name !== 'chromium-desktop', 'Matches the 1280 desktop layout of the report.'); });
test.afterEach(async ({ request }) => { for (const id of promoted.splice(0)) await demoteAgent(request, id); });

const LEAD = 'Section 1: the value now ';
const SELECTED = 'keeps maple trees, and almost every pine row still stands tall.';
const REWRITTEN = `${LEAD}counts the green tips a pine row gets when the soil is still damp. Almost no pine row gets them, though: nearly all of them stand in dry soil at the full rate, which on Ridge B is about nine for the first row against two damp.`;
const NEW_WORDS = ['Almost no pine row gets them', 'green tips', 'on Ridge B'];

async function open(browser: Browser, request: APIRequestContext, stamp: string) {
	const context = await browser.newContext({ viewport: { width: 1280, height: 960 } });
	const viewer = await context.newPage();
	const id = await createSession(request, `Writer ${stamp}`);
	promoted.push(id);
	const page = await context.newPage();
	await loginByUrl(page);
	await page.locator('.thread-item').filter({ hasText: `Writer ${stamp}` }).click({ timeout: 10_000 });
	const agent = { id, title: `Writer ${stamp}`, page };
	const body = `# Rewrite ${stamp}\n\nlead line ${stamp}\n\n${LEAD}${SELECTED}\n\ntail line ${stamp}\n`;
	const live = await agentCreatesSharedDocument(request, agent, `after-rewrite-${stamp}`, body);
	await openLiveDocument(viewer, live, `lead line ${stamp}`);
	await viewer.bringToFront();
	return { context, viewer, agent, live };
}

/** Select the tail of the line (after LEAD), as a person dragging over the end of a sentence would. */
async function selectTail(page: Page) {
	const line = page.locator('.cm-line').filter({ hasText: SELECTED });
	await expect(line).toHaveCount(1);
	await line.click({ position: { x: 1, y: 1 } });
	await page.keyboard.press('Home');
	for (let i = 0; i < LEAD.length; i++) await page.keyboard.press('ArrowRight');
	for (let i = 0; i < SELECTED.length; i++) await page.keyboard.press('Shift+ArrowRight');
	await expect.poll(() => page.evaluate(() => document.getSelection()?.toString() ?? '')).toBe(SELECTED);
	await expect(page.locator('.sel-comment')).toBeVisible();
}

async function agentRewrites(request: APIRequestContext, viewer: Page, agent: { id: string; page: Page }, live: LiveDocument) {
	const stamp = `${Date.now()}`;
	await seedMockResponses(request, [
		{ tool_calls: [{ id: `read-${stamp}`, name: 'read_file', arguments: JSON.stringify({ path: live.docPath }) }], finish_reason: 'tool_calls', match_thread: agent.id },
		{ tool_calls: [{ id: `edit-${stamp}`, name: 'edit_file', arguments: JSON.stringify({ path: live.docPath, old_string: `${LEAD}${SELECTED}`, new_string: REWRITTEN }) }], finish_reason: 'tool_calls', match_thread: agent.id },
		{ content: 'done', finish_reason: 'stop', match_thread: agent.id },
	]);
	const before = await readMockCallCount(request);
	await sendChatMessage(agent.page, 'Edit the document.');
	await expect.poll(() => readMockCallCount(request), { timeout: 30_000 }).toBeGreaterThanOrEqual(before + 3);
	await expect.poll(async () => (await serverText(request, live)).includes(SELECTED), { timeout: 20_000 }).toBe(false);
	await viewer.bringToFront();
	await expect(viewer.locator('.cm-content')).toContainText('Almost no pine row gets them');
}

test('@surface:live-document @comment-proof a comment is never stored on the agent\'s new words after the agent rewrites the selected line', async ({ browser, request }, testInfo) => {
	test.setTimeout(180_000);
	const stamp = `${Date.now()}`, text = `what does this mean ${stamp}`;
	const { context, viewer, agent, live } = await open(browser, request, stamp);
	try {
		const creates = observeCreates(viewer, live.artifactId);
		await selectTail(viewer);
		await viewer.locator('.sel-comment').click();
		await viewer.getByPlaceholder(placeholder).fill(text);
		await agentRewrites(request, viewer, agent, live);
		await seedMockResponses(request, [{ match_thread: agent.id, content: 'Saw the comment.', finish_reason: 'stop' }]);
		const submit = submitButton(viewer);
		if (await submit.isEnabled()) await submit.click();
		await viewer.waitForTimeout(3_000);
		await viewer.screenshot({ path: process.env.REPLAY_DIR ? `${process.env.REPLAY_DIR}/frame-1-after-rewrite-1280.png` : testInfo.outputPath('after-rewrite-1280.png'), animations: 'disabled' });
		const stored = await storedComments(request, live);
		// Either nothing was stored (the post was refused, the box kept the draft) or what was stored is not new text.
		for (const comment of stored) {
			const onNewWords = NEW_WORDS.some(words => comment.anchor_text.includes(words));
			expect(onNewWords, `stored on the agent's new words: ${JSON.stringify(comment)}`).toBe(false);
		}
		for (const payload of creates) {
			expect(NEW_WORDS.some(words => payload.anchor_text.includes(words)), `posted on the agent's new words: ${JSON.stringify(payload)}`).toBe(false);
		}
	} finally { await context.close(); }
});
