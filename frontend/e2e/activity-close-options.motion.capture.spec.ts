import { execSync } from 'node:child_process';
import path from 'node:path';
import { test, expect } from './support/test';
import { openAppPastLanding } from './support/corsia';

/**
 * A recording of the Activity task band's comment field at full motion, at the phone width: Comment opens the field,
 * Escape closes it and returns focus to Comment, Comment again, Send, and Open chat takes Comment's place. The band
 * before this change had no field, so there is no earlier transition to set beside it. Named with the head it ran on.
 */
test.use({ video: { mode: 'on', size: { width: 393, height: 852 } } });

const head = execSync('git rev-parse --short=7 HEAD', { encoding: 'utf8' }).trim();
const source = { thread_id: 'child', thread_label: 'Reviewer', project_id: null, project_label: null, parent_reviewed: true };
const taskItem = {
	key: 'task:permit', external_id: 'node-permit', renderer: 'task', kind: 'task', title: 'Renew the parking permit',
	raised_at: '2026-12-16T10:00:00Z', source, open: null, rank: null,
	detail: { plan_id: 'plan-1', node_id: 'node-permit', revision: 3, description: '1. Find the renewal form on the city site.\n2. Pay the fee and save the receipt.' },
};

test('@surface:attention the comment field opens, closes and sends (393 light, motion on)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	expect(execSync('git status --porcelain', { encoding: 'utf8' }).trim(), 'the checkout is clean').toBe('');
	await page.setViewportSize({ width: 393, height: 852 });
	await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'no-preference' });
	await page.route('**/api/attention/queue**', async (route) => {
		if (!route.request().url().includes('view=activity')) return route.fallback();
		await route.fulfill({ json: { count: 1, items: [taskItem], ranker: null, notifications: { count: 0, items: [] } } });
	});
	await openAppPastLanding(page);
	await page.getByRole('button', { name: 'Toggle sidebar' }).click();
	await page.getByRole('navigation', { name: 'Global' }).getByRole('button', { name: 'Activity' }).click();
	await page.locator('[data-activity-row]').filter({ hasText: taskItem.title }).click();
	await expect(page.getByRole('heading', { name: taskItem.title })).toBeVisible();
	await expect(page.locator('.version-overlay')).toContainText(`f ${head}`);
	const pause = () => page.waitForTimeout(700);
	await pause();
	await page.getByRole('button', { name: 'Comment' }).first().click();
	await expect(page.locator('.cmt-field')).toBeFocused();
	await pause();
	await page.keyboard.press('Escape');
	await expect(page.getByRole('button', { name: 'Comment' }).first()).toBeFocused();
	await pause();
	await page.getByRole('button', { name: 'Comment' }).first().click();
	await page.locator('.cmt-field').fill('Renew it online.');
	await pause();
	await page.getByRole('button', { name: 'Send' }).click();
	await expect(page.getByRole('button', { name: 'Open chat' })).toBeFocused();
	await pause();
	const video = page.video();
	await page.close();
	await video?.saveAs(path.join(process.env.PE_FRAME_DIR ?? info.outputDir, `task-comment-motion-393-${head}.webm`));
});
