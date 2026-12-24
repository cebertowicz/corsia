
import { test } from '../support/test';
import { expect } from '@playwright/test';
import {
	e2eModel,
	loginByUrl,
	saveEvidenceScreenshot,
	sendChatMessage,
	waitForWsConnected,
	TEST_TOKEN,
} from '../support/corsia';

const tok = encodeURIComponent(TEST_TOKEN);

test.describe('@flow:nav-shell @surface:navigation v2 shell — project scope + attach (real)', () => {
	test('palette → scope → scoped chat; move-to-project persists across reload', async ({ page, request }, testInfo) => {
		test.skip((page.viewportSize()?.width ?? 0) <= 1024, 'scope/attach logic is viewport-independent; verified on desktop');

		const stamp = Date.now();
		const projName = `e2e-scope-${stamp}`;

		const presp = await request.post(`/api/projects?token=${tok}`, { data: { name: projName, description: 'scope flow', status: 'active' } });
		expect(presp.ok()).toBeTruthy();
		const plist = await (await request.get(`/api/projects?token=${tok}&status=active`)).json();
		const proj = (plist.projects || []).find((p: any) => p.name === projName);
		expect(proj, 'seeded project present').toBeTruthy();
		const projId = proj.id;

		const loose = await (await request.post(`/api/threads?token=${tok}`, { data: { title: `loose-${stamp}`, model: e2eModel() } })).json();
		const looseId = loose.thread_id;
		expect(looseId).toBeTruthy();

		await loginByUrl(page);
		await waitForWsConnected(page);

		await expect(page.locator('button.section-header').filter({ hasText: 'Projects' })).toHaveCount(0);
		await expect(page.locator('.rail-scope-here')).toContainText('Workspace');

		await page.getByRole('button', { name: /Jump to/ }).click();
		await expect(page.locator('.palette')).toBeVisible();
		// The project row reads exactly its own name; the conductor row reads '<name> Conductor', so match the label exactly.
		const projRow = page.locator('.palette .res').filter({ has: page.locator('.res-label', { hasText: new RegExp(`^${projName.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}$`) }) });
		await expect(projRow).toBeVisible({ timeout: 10_000 });

		await projRow.click();
		await expect(page.locator('.palette')).toHaveCount(0);
		await expect(page.getByRole('button', { name: 'Back to workspace' })).toBeVisible({ timeout: 10_000 });
		// A project's Activity carries no right pane; the project's name shows in the main column. The app header names Activity (#3223 removed the heading).
		await expect(page.locator('.shell-header .h-title')).toHaveText('Activity');
		await expect(page.locator('main').first()).toContainText(projName);

		// Session creation is Send/Queue-only (#611/#612 removed create-on-keystroke);
		// actually send so a scoped session is created (a bare fill no longer does).
		// A project opens on its Activity, so start the chat from New chat.
		await page.getByRole('button', { name: 'New chat' }).first().click();
		await sendChatMessage(page, `scoped hello ${stamp}`);
		await expect.poll(async () => {
			const s = await (await request.get(`/api/threads?token=${tok}`)).json();
			return (s.threads || []).filter((x: any) => x.project_id === projId).length;
		}, { message: 'a new chat in this scope is tagged to the project', timeout: 10_000 }).toBeGreaterThan(0);

		await saveEvidenceScreenshot(page, testInfo, 'nav-shell-scope-scoped');

		await page.getByRole('button', { name: 'Back to workspace' }).click();
		await expect(page.locator('.rail-scope-here')).toContainText('Workspace');
		const looseRow = page.locator('.thread-item').filter({ hasText: `loose-${stamp}` });
		await expect(looseRow).toBeVisible({ timeout: 10_000 });
		await looseRow.click({ button: 'right' });
		await page.locator('.context-menu-item').filter({ hasText: 'Move to project' }).hover();
		await page.locator('.submenu .submenu-item').filter({ hasText: projName }).click();

		await expect.poll(async () => {
			const s = await (await request.get(`/api/threads?token=${tok}`)).json();
			return (s.threads || []).find((x: any) => x.id === looseId)?.project_id ?? null;
		}, { message: 'loose conversation now belongs to the project', timeout: 10_000 }).toBe(projId);

		await page.reload();
		await loginByUrl(page);
		const after = await (await request.get(`/api/threads?token=${tok}`)).json();
		expect((after.threads || []).find((x: any) => x.id === looseId)?.project_id).toBe(projId);
	});

	test('palette keyboard nav: ↓ and ↑ cross sections, and Enter opens the project', async ({ page, request }) => {
		test.skip((page.viewportSize()?.width ?? 0) <= 1024, 'keyboard model is viewport-independent; verified on desktop');

		const stamp = Date.now();
		const projName = `e2e-kbd-${stamp}`;
		expect((await request.post(`/api/projects?token=${tok}`, { data: { name: projName, status: 'active' } })).ok()).toBeTruthy();

		await loginByUrl(page);
		await waitForWsConnected(page);

		await page.getByRole('button', { name: /Jump to/ }).click();
		await expect(page.locator('.palette')).toBeVisible();

		await page.locator('.palette input').fill(projName);
		await expect(page.locator('.palette .res').filter({ has: page.locator('.res-label', { hasText: new RegExp(`^${projName.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}$`) }) })).toBeVisible({ timeout: 10_000 });

		// The palette opens with the project row selected and the conductor rows list each project's
		// conductor (#1689): one ArrowDown crosses to '<name> Conductor', ArrowUp returns to the project.
		await page.keyboard.press('ArrowDown');
		await expect(page.locator('.palette .res.sel .res-label')).toHaveText(`${projName} Conductor`);
		await page.keyboard.press('ArrowUp');
		await expect(page.locator('.palette .res.sel .res-label')).toHaveText(projName);

		await page.keyboard.press('Enter');
		await expect(page.locator('.palette')).toHaveCount(0);
		await expect(page.getByRole('button', { name: 'Back to workspace' })).toBeVisible({ timeout: 10_000 });
		// A project's Activity carries no right pane; the project's name shows in the main column. The app header names Activity (#3223 removed the heading).
		await expect(page.locator('.shell-header .h-title')).toHaveText('Activity');
		await expect(page.locator('main').first()).toContainText(projName);
	});
});
