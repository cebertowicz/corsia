import { test, expect } from '../support/test';
import { openAppPastLanding } from '../support/corsia';

// A keyboard press in an Activity pane that doesn't succeed leaves focus on the pressed button (#4159), in a real
// browser: the button is disabled while the press runs, which is what drops focus there.

const source = { thread_id: 'child', thread_label: 'Reviewer', project_id: null, project_label: null, parent_reviewed: true };
const detail = {
	id: 'decision-focus', plan_id: 'plan-1', node_id: 'node-decision', source_node_id: 'node-source',
	thread_id: 'child', title: 'Choose the next step', context: 'Choose what happens next.', tradeoff: 'Either can change later.',
	pick: 'one', recommendation: 'A', rationale: 'Ready to proceed.', other_enabled: true,
	options: [{ id: 'A', label: 'First step', detail: 'First detail' }, { id: 'B', label: 'Second step', detail: 'Second detail' }],
	order_key: 0, revision: 3, raised_at: '2026-11-24T10:00:00Z', source,
};
const item = { key: 'decision:focus', external_id: detail.id, renderer: 'decision', kind: 'decision', title: detail.title, raised_at: detail.raised_at, source, open: null, rank: null, detail };
const heldDetail = { id: 'held-focus', thread_id: 'child', title: 'Send the reply?', text: 'Here is the reply waiting to send.', recipient: 'the recipient', provider: 'Email', error: null, raised_at: detail.raised_at, source };
const heldItem = { key: 'message:held-focus', external_id: heldDetail.id, renderer: 'held-reply', kind: 'message', title: heldDetail.title, raised_at: heldDetail.raised_at, source, open: null, rank: null, detail: heldDetail };

for (const width of [1440, 393]) {
	test.describe(`at ${width}`, () => {
		test.beforeEach(async ({ page }) => {
			await page.setViewportSize({ width, height: width === 393 ? 852 : 900 });
		});

		async function openItem(page: import('@playwright/test').Page, title: string) {
			await openAppPastLanding(page);
			if (width === 393) await page.getByRole('button', { name: 'Toggle sidebar' }).click();
			await page.getByRole('navigation', { name: 'Global' }).getByRole('button', { name: 'Activity' }).click();
			await page.locator('[data-activity-row]').filter({ hasText: title }).click();
		}

		for (const [status, line, after] of [
			[500, 'Couldn’t save your answer.', 'Try again'],
			[409, 'This decision changed. Showing the latest.', 'Answer'],
		] as const) {
			test(`an answer refused or failed with ${status} keeps focus on its button`, async ({ page }, testInfo) => {
				test.setTimeout(180_000);
				await page.route('**/api/attention/queue**', (route) => route.request().url().includes('view=activity')
					? route.fulfill({ json: { count: 1, items: [item], ranker: null, notifications: { count: 0, items: [] } } })
					: route.fallback());
				await page.route('**/api/plans/decisions/decision-focus/answer', async (route) => {
					await new Promise((resolve) => setTimeout(resolve, 300));
					await route.fulfill({ status, json: {} });
				});
				await openItem(page, detail.title);
				await page.getByRole('group', { name: 'Choose one' }).getByRole('radio').first().check();
				const answer = page.getByRole('button', { name: 'Answer', exact: true });
				await answer.focus();
				await page.keyboard.press('Enter');
				await expect(page.getByRole('alert').filter({ hasText: line })).toBeVisible();
				await expect(page.getByRole('button', { name: after, exact: true })).toBeFocused();
				await page.screenshot({ path: testInfo.outputPath(`answer-${status}-${width}.png`), animations: 'disabled' });
			});
		}

		test('a failed Don’t send keeps focus on its button', async ({ page }, testInfo) => {
			test.setTimeout(180_000);
			await page.route('**/api/attention/queue**', (route) => route.request().url().includes('view=activity')
				? route.fulfill({ json: { count: 1, items: [heldItem], ranker: null, notifications: { count: 0, items: [] } } })
				: route.fallback());
			await page.route('**/api/held-replies/held-focus/decline', async (route) => {
				await new Promise((resolve) => setTimeout(resolve, 300));
				await route.fulfill({ status: 500, json: {} });
			});
			await openItem(page, heldDetail.title);
			const decline = page.getByRole('button', { name: 'Don’t send' });
			await decline.focus();
			await page.keyboard.press('Enter');
			await expect(page.getByRole('alert')).toBeVisible();
			await expect(page.getByRole('button', { name: 'Try again', exact: true })).toBeFocused();
			await page.screenshot({ path: testInfo.outputPath(`held-500-${width}.png`), animations: 'disabled' });
		});
	});
}
