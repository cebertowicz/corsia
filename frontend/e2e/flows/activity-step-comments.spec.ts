import { test, expect } from '../support/test';
import { openAppPastLanding, TEST_TOKEN } from '../support/corsia';
import { openDetails } from '../support/documentBar';
import { addPersonStep, agentReplies } from '../support/personStep';
import { comment, seed, settled, shot } from '../support/reviewFixtures';

test.use({ seedPerTest: true });

/** A person works through a document's comments from their own task: the agent's replies open the document's comment task, which takes neither the document nor the task's Done. */
for (const width of [1440, 393]) test(`resolving comments keeps the task's document and Done at ${width}`, async ({ page, request }, info) => {
	test.setTimeout(180_000);
	page.setDefaultTimeout(15_000);
	const doc = await seed(request, 'Runner setup');
	const threads = ['First point', 'Second point', 'Third point'];
	for (const [index, body] of threads.entries()) await comment(request, doc, body, index + 1);
	addPersonStep(doc.threadId, doc.artifactId);
	await page.setViewportSize({ width, height: width === 393 ? 852 : 900 });
	await openAppPastLanding(page);
	if (width === 393) await page.getByRole('button', { name: 'Toggle sidebar' }).click();
	await page.getByRole('navigation', { name: 'Global' }).getByRole('button', { name: 'Activity' }).click();
	const row = page.locator('[data-activity-row]').filter({ hasText: 'Set up the workspace' });
	await expect(row).toBeVisible();
	await row.click();
	const editor = page.locator('.pane-col .cm-content');
	const done = page.locator('.pane-col').getByRole('button', { name: 'Done', exact: true });
	await expect(editor).toContainText('Step 1:');
	await expect(done).toBeVisible();
	await editor.evaluate((el) => { (window as unknown as { __stepEditor: Element }).__stepEditor = el; });
	await shot(page, `step-${width}-before`, info);

	agentReplies(doc.threadId, doc.artifactId);
	// The replies are written straight to the store, which tells no page. The person's own next comment sends the change a real reply sends.
	const own = await request.post(`/api/artifacts/${doc.artifactId}/comments`, { params: { token: TEST_TOKEN }, data: { body: 'A note on the whole document', delivery_policy: 'immediate' } });
	expect(own.ok(), await own.text()).toBeTruthy();
	await expect(page.getByRole('button', { name: /^4 comments, 3 unread/ }).first()).toBeVisible();
	await shot(page, `step-${width}-replied`, info);
	await expect(editor, 'the document stays open when the agent replies').toContainText('Step 1:');
	await expect(done).toBeVisible();
	for (const [index, body] of threads.slice(0, 2).entries()) {
		await page.locator('.pane-col .cm-comment-anchor').first().click();
		const card = page.getByRole('region', { name: /^Comment by/ }).filter({ hasText: body });
		await expect(card).toBeVisible();
		await settled(page);
		await card.getByRole('button', { name: 'Resolve', exact: true }).or(page.getByRole('dialog', { name: 'Document comments' }).getByRole('button', { name: 'Resolve', exact: true })).first().click();
		await expect(page.locator('.pane-col .cm-comment-anchor')).toHaveCount(threads.length - index - 1);
		if (width === 393) {
			const close = page.getByRole('button', { name: 'Close comments' });
			if (await close.isVisible()) await close.click();
			await expect(page.getByRole('dialog', { name: 'Document comments' })).toBeHidden();
		}
		await page.evaluate(() => window.dispatchEvent(new Event('focus')));
		await settled(page);
		await shot(page, `step-${width}-resolved-${index + 1}`, info);
		await expect(editor, 'the document stays open').toContainText('Step 1:');
		expect(await editor.evaluate((el) => el === (window as unknown as { __stepEditor: Element }).__stepEditor), 'and is the same view').toBe(true);
		await expect(done, 'the task keeps its Done').toBeVisible();
	}
	const details = await openDetails(page);
	await expect(details.getByText('1 comment to review')).toBeVisible();
	await expect(details.getByRole('button', { name: 'Dismiss all', exact: true })).toBeVisible();
	await shot(page, `step-${width}-details`, info);
});
