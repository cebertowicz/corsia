import { test, expect } from '../support/test';
import { openAppPastLanding } from '../support/corsia';

// An answer that lands after the person moved on leaves the next decision's unsent reply alone (#4634).

const source = { thread_id: 'child', thread_label: 'Reviewer', project_id: null, project_label: null, parent_reviewed: true };
const decision = (id: string, title: string) => {
	const detail = {
		id, plan_id: 'plan-1', node_id: `node-${id}`, source_node_id: 'node-source',
		thread_id: 'child', title, context: 'Choose what happens next.', tradeoff: 'Either can change later.',
		pick: 'one', recommendation: 'A', rationale: 'Ready to proceed.', other_enabled: true,
		options: [{ id: 'A', label: 'First step', detail: 'First detail' }, { id: 'B', label: 'Second step', detail: 'Second detail' }],
		order_key: 0, revision: 3, raised_at: '2026-11-24T10:00:00Z', source,
	};
	return { key: `decision:${id}`, external_id: id, renderer: 'decision', kind: 'decision', title, raised_at: detail.raised_at, source, open: null, rank: null, detail };
};
const first = decision('late-first', 'Pick the trail route');
const second = decision('late-second', 'Pick the crew size');
const third = decision('late-third', 'Pick the start date');

for (const width of [1440, 393]) {
	test(`a reply typed on the next decision stays when the answer before it lands late, at ${width}`, async ({ page }, testInfo) => {
		test.setTimeout(180_000);
		await page.setViewportSize({ width, height: width === 393 ? 852 : 900 });
		let items = [first, second, third];
		await page.route('**/api/attention/queue**', (route) => route.request().url().includes('view=activity')
			? route.fulfill({ json: { count: items.length, items, ranker: null, notifications: { count: 0, items: [] } } })
			: route.fallback());
		let land = () => {};
		const held = new Promise<void>((resolve) => { land = resolve; });
		await page.route('**/api/plans/decisions/late-first/answer', async (route) => {
			await held;
			items = [second, third];
			await route.fulfill({ json: { status: 'success', decision: {} } });
		});
		const open = async (title: string) => {
			await page.locator('[data-activity-row]').filter({ hasText: title }).click();
			await expect(page.getByRole('heading', { name: title })).toBeVisible();
		};

		// A phone shows one item at a time: the header's button leads back to the list.
		const openNext = async (title: string) => {
			if (width === 393) await page.locator('main').getByRole('button', { name: /^Your tasks/ }).click();
			await open(title);
		};

		await openAppPastLanding(page);
		if (width === 393) await page.getByRole('button', { name: 'Toggle sidebar' }).click();
		await page.getByRole('navigation', { name: 'Global' }).getByRole('button', { name: 'Activity' }).click();
		await open(first.title);
		await page.getByRole('radio', { name: /First step/ }).check();
		await page.getByRole('button', { name: 'Answer', exact: true }).click();

		await openNext(second.title);
		await page.getByRole('radio', { name: 'Something else' }).check();
		await page.getByRole('textbox', { name: 'Your answer' }).fill('Two crews of twelve');
		const answered = page.waitForResponse((response) => response.url().includes('/late-first/answer'));
		land();
		await answered;
		await expect(page.locator('[data-activity-row]').filter({ hasText: first.title })).toHaveCount(0);

		await openNext(third.title);
		await openNext(second.title);
		await page.screenshot({ path: testInfo.outputPath(`late-answer-${width}.png`), animations: 'disabled' });
		await expect(page.getByRole('radio', { name: 'Something else' })).toBeChecked();
		await expect(page.getByRole('textbox', { name: 'Your answer' })).toHaveValue('Two crews of twelve');
	});
}
