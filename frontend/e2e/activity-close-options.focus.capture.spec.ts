import { execSync } from 'node:child_process';
import path from 'node:path';
import { test, expect } from './support/test';
import type { Page, TestInfo } from '@playwright/test';
import { openAppPastLanding } from './support/corsia';

/**
 * Where focus lands after the person settles a task with the keyboard: Done, then Won't do, then the last one.
 * Each press takes its own control and pane away, so without the move focus falls to the page. Recorded at full
 * motion at 1440, every press made with the keyboard, and each landing read back from `document.activeElement`.
 */
test.use({ video: { mode: 'on', size: { width: 1440, height: 900 } } });

const head = execSync('git rev-parse --short=7 HEAD', { encoding: 'utf8' }).trim();
const source = { thread_id: 'child', thread_label: 'Reviewer', project_id: null, project_label: null, parent_reviewed: true };

/** Three tasks, so the middle one's follower and the last one's absence are both reachable. */
const items = ['Renew the parking permit', 'Book the porta-potty', 'Print the sign-in sheets'].map((title, index) => ({
	key: `task:${index}`, external_id: `node-${index}`, renderer: 'task', kind: 'task', title,
	raised_at: '2026-12-16T10:00:00Z', source, open: null, rank: null,
	detail: { plan_id: 'plan-1', node_id: `node-${index}`, revision: 3, description: '1. One step.' },
}));

/** Tabs until the named control holds focus, so every press in the recording is a real key press. */
async function tabTo(page: Page, name: string) {
	for (let press = 0; press < 80; press += 1) {
		const at = await page.evaluate(() => document.activeElement?.textContent?.trim() || document.activeElement?.tagName || '');
		if (at === name) return press;
		await page.keyboard.press('Tab');
	}
	throw new Error(`Tab never reached "${name}"`);
}

const focused = (page: Page) => page.evaluate(() => {
	const node = document.activeElement;
	if (!node || node === document.body) return 'body';
	return `${node.tagName.toLowerCase()}${node.className ? `.${String(node.className).split(' ')[0]}` : ''}: ${(node.textContent ?? '').trim().slice(0, 40) || node.getAttribute('aria-label') || ''}`;
});

test('@surface:attention focus after Done and Won’t do (1440, full motion)', async ({ page }, info: TestInfo) => {
	test.skip(info.project.name !== 'chromium-desktop');
	expect(execSync('git status --porcelain', { encoding: 'utf8' }).trim(), 'the checkout is clean').toBe('');
	let remaining = [...items];
	await page.route('**/api/attention/queue**', async (route) => {
		if (!route.request().url().includes('view=activity')) return route.fallback();
		await route.fulfill({ json: { count: remaining.length, items: remaining, ranker: null, notifications: { count: 0, items: [] } } });
	});
	// The mock instance holds no such plan, so the settle is answered here and the item leaves the queue.
	await page.route('**/api/plans/*/mutations**', async (route) => {
		const body = route.request().postDataJSON() as { params?: { node_id?: string } };
		const nodeId = body?.params?.node_id;
		remaining = remaining.filter((item) => item.detail.node_id !== nodeId);
		await route.fulfill({ json: { ok: true } });
	});
	await page.setViewportSize({ width: 1440, height: 900 });
	await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'no-preference' });
	await openAppPastLanding(page);
	await page.getByRole('navigation', { name: 'Global' }).getByRole('button', { name: 'Activity' }).click();
	await expect(page.getByRole('heading', { name: items[0].title })).toBeVisible();
	await expect(page.locator('.version-overlay')).toContainText(`f ${head}`);
	const pause = () => page.waitForTimeout(700);
	await pause();

	const landed: string[] = [];
	for (const [label, title] of [['Done', items[0].title], ['Won’t do', items[1].title], ['Done', items[2].title]] as const) {
		await tabTo(page, label);
		await pause();
		await page.keyboard.press('Enter');
		await page.waitForTimeout(900);
		const at = await focused(page);
		landed.push(`${label} on "${title}" -> ${at}`);
		info.annotations.push({ type: 'focus-landing', description: `${label} on "${title}" lands on ${at}` });
		await pause();
	}
	console.info('FOCUS_LANDING', JSON.stringify(landed));
	const video = page.video();
	await page.close();
	await video?.saveAs(path.join(process.env.PE_FRAME_DIR ?? info.outputDir, `task-focus-after-close-1440-${head}.webm`));
});