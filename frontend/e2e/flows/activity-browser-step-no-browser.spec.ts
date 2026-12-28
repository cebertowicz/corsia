import { execFileSync } from 'node:child_process';
import path from 'node:path';
import { test, expect } from '../support/test';
import { createThread, loginByUrl } from '../support/corsia';

/** Seed a person step the shared browser's guard opened, in a thread whose browser has no page. */
function seedGuardStep(thread: string, title: string): void {
	const python = process.env.CORSIA_E2E_BACKEND_PYTHON;
	const workspace = process.env.CORSIA_E2E_WORKSPACE;
	const state = process.env.CORSIA_E2E_STATE_DIR;
	if (!python || !workspace || !state || process.env.CORSIA_E2E_MOCK !== '1') throw new Error('Disposable e2e-local state required');
	const script = [
		'import sys',
		'from infra.database import get_db',
		'from plans import service',
		'db = get_db()',
		'plan = service.ensure_plan("thread", sys.argv[1], db=db)',
		'service.add_node(plan.id, kind="task", title=sys.argv[2], acceptance_criteria="The person is past the page", description="Finish the step in the shared browser.", assignee="user", actor_id=None, provenance="browser.password_guard", db=db)',
		'db.commit()',
	].join('\n');
	execFileSync(python, ['-c', script, thread, title], {
		cwd: path.resolve('..'), encoding: 'utf8',
		env: { ...process.env, PYTHONPATH: 'backend', CORSIA_TEST_MODE: '1', CORSIA_ANALYTICS_DISABLE: '1', CORSIA_WORKSPACE: workspace, CORSIA_STATE_DIR: state },
	});
}

test('Activity shows the shared browser for a guard step even when its thread has no page', async ({ page, request }, info) => {
	const phone = info.project.name === 'chromium-mobile';
	await page.setViewportSize(phone ? { width: 393, height: 852 } : { width: 1440, height: 900 });
	const title = `activity-no-browser-${Date.now()}`;
	const thread = await createThread(request, title);
	seedGuardStep(thread, 'Sign in to the fixture');
	await loginByUrl(page);
	if (phone) await page.getByRole('button', { name: 'Toggle sidebar' }).click();
	await page.getByRole('button', { name: 'Activity', exact: true }).click();
	const row = page.locator('[data-activity-row]').filter({ hasText: 'Sign in to the fixture' });
	await expect(row).toBeVisible();
	await row.click();
	const pane = page.locator('.pane-col');
	if (process.env.ACTIVITY_BASELINE) await expect(pane.getByText('Finish the step in the shared browser.')).toBeVisible();
	else await expect(pane.getByText('Type an address above')).toBeVisible({ timeout: 30_000 });
	await page.waitForTimeout(1500);
	if (!process.env.ACTIVITY_BASELINE) await expect(pane.getByText('Type an address above')).toBeVisible();
	if (phone && !process.env.ACTIVITY_BASELINE) {
		// With no page open there is nothing to type into, so a tap must not select the typing field and raise the keyboard.
		const canvas = pane.locator('canvas[aria-label="Shared browser"]');
		const box = (await canvas.boundingBox())!;
		await page.touchscreen.tap(box.x + box.width / 2, box.y + box.height / 4);
		await expect(canvas).toBeFocused();
	}
	if (!process.env.ACTIVITY_BASELINE) {
		// The steps rest folded in the bar under the browser; its question line opens them.
		const line = pane.locator('.rb-dock-ask');
		await expect(line).toHaveAttribute('aria-expanded', 'false');
		await line.click();
		await expect(line).toHaveAttribute('aria-expanded', 'true');
	}
	await expect(pane.getByText('Finish the step in the shared browser.')).toBeVisible();
	await expect(pane.getByRole('button', { name: 'Done' })).toBeVisible();
	const suffix = process.env.ACTIVITY_BASELINE ? 'before' : 'after';
	if (process.env.ACTIVITY_OUT) await page.screenshot({ path: path.join(process.env.ACTIVITY_OUT, `activity-signin-${phone ? 393 : 1440}-${suffix}.png`), animations: 'disabled' });
});
