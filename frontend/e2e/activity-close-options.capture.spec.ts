import { execSync } from 'node:child_process';
import { test, expect } from './support/test';
import type { Page, TestInfo } from '@playwright/test';
import path from 'node:path';
import { openAppPastLanding } from './support/corsia';

/**
 * Frames for the Activity item's close options: a task's Comment / Won't do / Done row with its
 * comment field, and a decision's Comment beside Answer, at the widths the band is built for.
 *
 * Every frame is stamped with the head it was captured on, in its name and checked on screen: the
 * tree must be clean, so the build's own stamp carries no dirty mark and agrees with the name.
 */
const head = execSync('git rev-parse --short=7 HEAD', { encoding: 'utf8' }).trim();
const source = { thread_id: 'child', thread_label: 'Reviewer', project_id: null, project_label: null, parent_reviewed: true };
const raised = '2026-12-16T10:00:00Z';
const taskItem = {
	key: 'task:permit', external_id: 'node-permit', renderer: 'task', kind: 'task', title: 'Renew the parking permit',
	raised_at: raised, source, open: null, rank: null,
	detail: {
		plan_id: 'plan-1', node_id: 'node-permit', revision: 3,
		description: '1. Find the renewal form on the city site.\n2. Pay the fee and save the receipt.',
	},
};
const decisionDetail = {
	id: 'decision-1', plan_id: 'plan-1', node_id: 'node-decision', source_node_id: 'node-source', thread_id: 'child',
	title: 'Where should decision state live?', context: 'Choose one canonical home.', tradeoff: 'A table adds another row.',
	pick: 'one', recommendation: 'B', rationale: 'Reuse the existing identity.',
	options: [{ id: 'A', label: 'Add a table', detail: 'Adds one table.' }, { id: 'B', label: 'Reuse the identity', detail: 'No schema change.' }],
	other_enabled: true, order_key: 0, revision: 3, raised_at: raised, source,
};
const decisionItem = {
	key: 'decision:one', external_id: 'decision-1', renderer: 'decision', kind: 'decision', title: decisionDetail.title,
	raised_at: raised, source, open: null, rank: null, detail: decisionDetail,
};

async function openItem(page: Page, width: number, item: typeof taskItem, title: string) {
	await page.route('**/api/attention/queue**', async (route) => {
		if (!route.request().url().includes('view=activity')) return route.fallback();
		await route.fulfill({ json: { count: 1, items: [item], ranker: null, notifications: { count: 0, items: [] } } });
	});
	await openAppPastLanding(page);
	if (width === 393) await page.getByRole('button', { name: 'Toggle sidebar' }).click();
	await page.getByRole('navigation', { name: 'Global' }).getByRole('button', { name: 'Activity' }).click();
	if (width === 393) await page.locator('[data-activity-row]').filter({ hasText: title }).click();
	await expect(page.getByRole('heading', { name: title })).toBeVisible();
}

/**
 * The frame, named with the head it was taken on. The checkout must be clean first: the app's own
 * stamp is read from git at serve time, and a dirty tree marks it, which would make the name a lie.
 */
async function capture(page: Page, info: TestInfo, name: string) {
	expect(
		execSync('git status --porcelain', { encoding: 'utf8' }).trim(),
		'the checkout is clean, so the build stamp carries no dirty mark',
	).toBe('');
	// What the person's own screen says about the code in front of it: this head, both halves, unmarked.
	await expect(page.locator('.version-overlay')).toContainText(`b ${head}`);
	await expect(page.locator('.version-overlay')).toContainText(`f ${head}`);
	await expect(page.locator('.version-overlay')).not.toContainText('†');
	await page.screenshot({
		path: path.join(process.env.PE_FRAME_DIR ?? info.outputDir, `${name}-${head}.png`),
		fullPage: true, animations: 'disabled',
	});
}

/** The band's own controls, in order. A button's text carries the whitespace Svelte keeps around it. */
async function bandLabels(page: Page) {
	return (await page.locator('.rb-actions button').allTextContents()).map((text) => text.trim());
}

async function openBand(
	page: Page, info: TestInfo, name: string, item: typeof taskItem, title: string,
	width: number, scheme: 'light' | 'dark' = 'light',
) {
	await page.setViewportSize({ width, height: width === 393 ? 852 : 900 });
	await page.emulateMedia({ colorScheme: scheme, reducedMotion: 'reduce' });
	await openItem(page, width, item, title);
	await capture(page, info, name);
}

/** The comment field open with something typed, then the receipt of sending it. */
async function openField(page: Page, info: TestInfo, prefix: string, width: number, scheme: 'light' | 'dark') {
	await page.setViewportSize({ width, height: width === 393 ? 852 : 900 });
	await page.emulateMedia({ colorScheme: scheme, reducedMotion: 'reduce' });
	await openItem(page, width, taskItem, taskItem.title);
	await page.getByRole('button', { name: 'Comment' }).first().click();
	const field = page.locator('.cmt-field');
	await expect(field).toBeVisible();
	await field.fill('The permit office moved online; renew it there.');
	await capture(page, info, `task-comment-field-${prefix}`);

	// Sending it settles nothing: the band's own line says it went, and Open chat takes Comment's place, focused.
	await page.getByRole('button', { name: 'Send' }).click();
	await expect(page.getByText('Comment sent')).toBeVisible();
	await expect(page.getByRole('button', { name: 'Open chat' })).toBeFocused();
	// The field fades out as Open chat arrives; the frame is the band once it has gone.
	await expect(page.locator('.cmt')).toHaveCount(0);
	expect(await bandLabels(page)).toEqual(['Open chat', 'Won’t do', 'Done']);
	await capture(page, info, `task-comment-sent-${prefix}`);
}

/** A decision's comment field open and empty: its placeholder says a comment is not an answer. */
async function openDecisionField(page: Page, info: TestInfo, prefix: string, width: number, scheme: 'light' | 'dark') {
	await page.setViewportSize({ width, height: width === 393 ? 852 : 900 });
	await page.emulateMedia({ colorScheme: scheme, reducedMotion: 'reduce' });
	await openItem(page, width, decisionItem, decisionDetail.title);
	await page.getByRole('button', { name: 'Comment' }).first().click();
	const field = page.locator('.cmt-field');
	await expect(field).toBeFocused();
	await expect(field).toHaveAttribute('placeholder', 'Ask or tell the agent something. This doesn’t answer the decision.');
	// Send is the band's one filled button while the field is up; Answer drops back.
	await expect(page.locator('.rb-actions button', { hasText: 'Answer' })).not.toHaveClass(/primary/);
	await capture(page, info, `decision-comment-field-${prefix}`);
}

test('@surface:attention a task’s close options (1440 light)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openBand(page, info, 'task-band-1440', taskItem, taskItem.title, 1440);
	expect(await bandLabels(page)).toEqual(['Comment', 'Won’t do', 'Done']);
	// The item's own two steps, as the pane's numbered list renders them: the numbers are the list's.
	const steps = page.locator('ol.body.steps li');
	await expect(steps).toHaveCount(2);
	await expect(steps.nth(0)).toHaveText('Find the renewal form on the city site.');
	await expect(steps.nth(1)).toHaveText('Pay the fee and save the receipt.');
});

test('@surface:attention a task’s close options (393 light)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openBand(page, info, 'task-band-393', taskItem, taskItem.title, 393);
	await expect(page.locator('.rb-actions button')).toHaveCount(3);
});

test('@surface:attention a task’s close options (393 dark)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openBand(page, info, 'task-band-393-dark', taskItem, taskItem.title, 393, 'dark');
	await expect(page.locator('.rb-actions button')).toHaveCount(3);
});

test('@surface:attention the comment field, open and sent (task 1440 light)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openField(page, info, '1440', 1440, 'light');
});

test('@surface:attention the comment field, open and sent (task 393 light)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openField(page, info, '393', 393, 'light');
});

test('@surface:attention the comment field, open and sent (task 393 dark)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openField(page, info, '393-dark', 393, 'dark');
});

test('@surface:attention a decision’s Comment beside Answer (1440 light)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openBand(page, info, 'decision-band-1440', decisionItem, decisionDetail.title, 1440);
	expect(await bandLabels(page)).toEqual(['Comment', 'Answer']);
});

test('@surface:attention a decision’s Comment beside Answer (393 light)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openBand(page, info, 'decision-band-393', decisionItem, decisionDetail.title, 393);
	await expect(page.locator('.rb-actions button')).toHaveCount(2);
});

test('@surface:attention a decision’s Comment beside Answer (393 dark)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openBand(page, info, 'decision-band-393-dark', decisionItem, decisionDetail.title, 393, 'dark');
	await expect(page.locator('.rb-actions button')).toHaveCount(2);
});

/** Every control in the band lies inside the band and the window: none pushed past an edge. */
async function expectBandControlsInside(page: Page) {
	const band = await page.locator('.rb-dock').boundingBox();
	const width = page.viewportSize()?.width ?? 0;
	expect(band, 'the band is on screen').not.toBeNull();
	for (const button of await page.locator('.rb-dock button:visible').all()) {
		const box = await button.boundingBox();
		const name = (await button.textContent())?.trim();
		expect(box, `${name} is on screen`).not.toBeNull();
		expect(box!.x, `${name} starts inside the band`).toBeGreaterThanOrEqual(band!.x - 0.5);
		expect(box!.x + box!.width, `${name} ends inside the band`).toBeLessThanOrEqual(band!.x + band!.width + 0.5);
		expect(box!.x + box!.width, `${name} ends inside the window`).toBeLessThanOrEqual(width + 0.5);
	}
}

// Widths where the item pane is narrow: just above the phone breakpoint, beside the list, and with the Workspace panel open.
for (const width of [769, 900, 1100]) {
	test(`@surface:attention the band's controls stay inside a narrow pane (${width})`, async ({ page }, info) => {
		test.skip(info.project.name !== 'chromium-desktop');
		await page.setViewportSize({ width, height: 900 });
		await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
		await openItem(page, width, taskItem, taskItem.title);
		await expectBandControlsInside(page);
		await capture(page, info, `task-band-${width}`);
		await page.getByRole('button', { name: 'Comment' }).first().click();
		await page.locator('.cmt-field').fill('The permit office moved online; renew it there.');
		await expectBandControlsInside(page);
		await capture(page, info, `task-comment-field-${width}`);
		await page.getByRole('button', { name: 'Send' }).click();
		await expect(page.locator('.cmt')).toHaveCount(0);
		await expectBandControlsInside(page);
		await capture(page, info, `task-comment-sent-${width}`);
	});

	test(`@surface:attention a decision's band stays inside a narrow pane (${width})`, async ({ page }, info) => {
		test.skip(info.project.name !== 'chromium-desktop');
		await page.setViewportSize({ width, height: 900 });
		await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
		await openItem(page, width, decisionItem, decisionDetail.title);
		await expectBandControlsInside(page);
		await capture(page, info, `decision-band-${width}`);
	});
}

test('@surface:attention a decision’s comment field (1440 light)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openDecisionField(page, info, '1440', 1440, 'light');
});

test('@surface:attention a decision’s comment field (393 light)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openDecisionField(page, info, '393', 393, 'light');
});