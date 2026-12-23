import path from 'node:path';
import type { Page } from '@playwright/test';
import { test, expect } from '../support/test';
import { createThread, loginByUrl, sidebarThread, TEST_TOKEN } from '../support/corsia';
import { openFilesButton } from '../support/documentBar';
import { createDocument } from '../support/documentOpen';
import { isolatedDb, setDeliveryPreference } from '../support/heldComments';
import { selectReadingPassage } from '../support/phoneReading';
import { raiseAsk } from '../support/reviewAsk';
import { settled } from '../support/reviewFixtures';

test.use({ seedPerTest: true, video: process.env.ACTIVITY_OUT ? 'on' : 'off' });

const PASSAGE = 'The first ring ships on Monday.';

/** Who a person's comments on a document were handed to, and whether each batch became a task for them. */
const handedTo = (artifactId: string): Array<{ recipient: string; state: string; task: boolean }> => JSON.parse(isolatedDb([
	'rows = connection.execute("SELECT recipient_id, state, delivered_node_id FROM doc_feedback_batches WHERE author_kind=\'user\' AND artifact_id=?", (sys.argv[2],)).fetchall()',
	'print(json.dumps([{"recipient": r[0], "state": r[1], "task": r[2] is not None} for r in rows]))',
], artifactId));

/** A document opened from Activity is a tab of the chat it came from: its links, comments and tabs are that chat's. */
test('a document opened from Activity uses its chat’s tabs', async ({ page, request }, info) => {
	test.setTimeout(180_000);
	page.setDefaultTimeout(15_000);
	const phone = info.project.name === 'chromium-mobile';
	await page.setViewportSize(phone ? { width: 393, height: 852 } : { width: 1440, height: 900 });
	const frame = async (name: string) => {
		await settled(page);
		await page.screenshot({ path: path.join(process.env.ACTIVITY_OUT ?? info.outputDir, `tabs-${phone ? 393 : 1440}-${name}.png`), animations: 'disabled' });
	};
	const openActivity = async (view: Page) => {
		if (phone) await view.getByRole('button', { name: 'Toggle sidebar' }).click();
		await view.getByRole('navigation', { name: 'Global' }).getByRole('button', { name: 'Activity' }).click();
	};

	const title = `activity-tabs-${Date.now()}`;
	const threadId = await createThread(request, title);
	const notes = await createDocument(request, threadId, `${title}-notes.md`);
	const planPath = path.join(path.dirname(notes.docPath), `${title}-plan.md`);
	const created = await request.put('/api/files/content', {
		params: { token: TEST_TOKEN },
		data: { path: planPath, text: `# Plan\n\n${PASSAGE}\n\nRead [the notes](./${notes.name}) first.\n`, thread_id: threadId, create: true },
	});
	expect(created.ok(), await created.text()).toBeTruthy();
	const planId = (await created.json()).artifact.id as string;
	await setDeliveryPreference(request, true);
	raiseAsk(threadId, planId, 'Review the plan');

	await loginByUrl(page);
	await openActivity(page);
	const row = page.locator('[data-activity-row]').filter({ hasText: 'Review the plan' });
	await expect(row).toBeVisible({ timeout: 20_000 });
	await row.click();
	const editor = page.locator('.pane-col .cm-content');
	await expect(editor).toContainText(PASSAGE);
	await frame('1-opened');

	await page.locator('.pane-col .cm-md-link-open', { hasText: 'the notes' }).click();
	await expect(editor, 'the link opens in the pane it was pressed in').toContainText(notes.body);
	if (phone) await expect(openFilesButton(page, 2)).toBeVisible();
	else {
		await expect(page.locator('.pane-col').getByRole('tab')).toHaveCount(2);
		await expect(page.locator('.pane-col').getByRole('tab', { selected: true }), 'the new tab is scrolled fully into the strip').toBeInViewport({ ratio: 0.99 });
		await expect(page.locator('.pane-col .tab-wrap.active .tab-close'), 'with its close').toBeInViewport({ ratio: 0.99 });
	}
	await frame('2-link-pressed');

	// Pressing the open row brings the item's own document back in front of the chat's other tabs.
	if (phone) {
		await openFilesButton(page, 2).click();
		await page.getByRole('dialog', { name: 'Open side panel items' }).getByRole('button', { name: /plan/i }).first().click();
	} else await row.click();
	await expect(editor).toContainText(PASSAGE);

	await selectReadingPassage(page, PASSAGE);
	await page.locator('.sel-comment').click();
	await page.getByPlaceholder('Comment, or @ to tag an agent').fill('Why Monday?');
	await page.locator('.composer').getByRole('button', { name: 'Comment', exact: true }).click();
	await expect.poll(() => handedTo(planId), { message: 'the comment reaches the chat’s agent', timeout: 20_000 })
		.toEqual([{ recipient: threadId, state: 'delivered', task: true }]);
	await frame('3-commented');

	if (phone) {
		const sheet = page.getByRole('dialog', { name: 'Document comments' });
		await sheet.getByRole('button', { name: 'Close', exact: true }).click();
		await expect(sheet).toBeHidden();
		await page.locator('main').getByRole('button', { name: /^Your tasks|^Notifications/ }).click();
		await page.getByRole('button', { name: 'Toggle sidebar' }).click();
	}
	await sidebarThread(page, title).click();
	if (phone) await expect(openFilesButton(page, 2)).toBeVisible();
	else await expect(page.getByRole('tablist', { name: 'Open side panel items' }).getByRole('tab')).toHaveCount(2);
	await expect(page.locator('.cm-content')).toContainText(PASSAGE);
	await frame('4-in-the-chat');
});
