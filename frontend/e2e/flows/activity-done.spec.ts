import { execFile } from 'node:child_process';
import { resolve } from 'node:path';
import { promisify } from 'node:util';
import { test, expect } from '../support/test';
import { createThread, openAppPastLanding } from '../support/corsia';

// What is real: the disposable mock backend, the plan service that raises the person's tasks, the Activity read, Done's
// write and the re-read after it, and the app header drawing the open item's set-aside control. Nothing on the page is mocked.

test.use({ seedPerTest: true });

const run = promisify(execFile);
const TITLES = ['Sign the bank form', 'Call the venue', 'Renew the permit'];

/** Raises the person's tasks on the thread's plan through the plan service, as an agent would. */
async function raiseTasks(thread: string) {
	const python = process.env.CORSIA_E2E_BACKEND_PYTHON;
	const workspace = process.env.CORSIA_E2E_WORKSPACE;
	const state = process.env.CORSIA_E2E_STATE_DIR;
	if (!python || !workspace || !state) throw new Error('requires the disposable e2e-local environment');
	await run(python, ['-c', [
		'import sys, uuid',
		'from infra.database import write_transaction',
		'from plans import public',
		'thread = sys.argv[1]',
		'with write_transaction(None, scope="e2e_activity_done") as db:',
		'    owner = db.execute("SELECT user_id, project_id FROM threads WHERE id=?", (thread,)).fetchone()',
		'    actor = public.PlanActor(thread, owner["user_id"], owner["project_id"])',
		'    plan = public.ensure_current_plan(actor=actor, db=db)["plan"]["id"]',
		'    for title in sys.argv[2:]:',
		'        public.mutate(plan, "add", {"title": title, "acceptance_criteria": "Done", "size": "XS", "assignee": "user",',
		'            "intent": "Finish the errand", "description": "Do it in person. Already tried: doing it online."},',
		'            actor=actor, provenance="test.activity_done", mutation_id=uuid.uuid4().hex, db=db)',
	].join('\n'), thread, ...TITLES], {
		cwd: resolve('..', 'backend'),
		env: { ...process.env, CORSIA_WORKSPACE: workspace, CORSIA_STATE_DIR: state, CORSIA_TEST_MODE: '1', CORSIA_ANALYTICS_DISABLE: '1' },
		timeout: 15_000,
	});
}

for (const width of [1440, 393]) test(`Done moves through the tasks to the last one at ${width}`, async ({ page, request }, info) => {
	test.skip(process.env.CORSIA_E2E_MOCK !== '1' || info.project.name !== 'chromium-desktop');
	test.setTimeout(180_000);
	const phone = width === 393;
	const errors: string[] = [];
	page.on('pageerror', (error) => errors.push(error.message));
	await page.setViewportSize({ width, height: phone ? 852 : 900 });
	await raiseTasks(await createThread(request, 'Errands'));
	await openAppPastLanding(page);
	if (phone) await page.getByRole('button', { name: 'Toggle sidebar' }).click();
	await page.getByRole('navigation', { name: 'Global' }).getByRole('button', { name: 'Activity' }).click();
	const rows = page.locator('[data-activity-row]');
	await expect(rows).toHaveCount(TITLES.length);
	await rows.first().click();

	const pane = page.locator('.pane-col');
	const aside = page.locator('header').getByRole('button', { name: /^Set aside / });
	for (let left = TITLES.length - 1; left >= 0; left -= 1) {
		const title = await pane.getByRole('heading', { level: 1 }).innerText();
		await expect(aside).toHaveAccessibleName(`Set aside ${title}`);
		await pane.getByRole('button', { name: 'Done', exact: true }).click();
		await expect(rows).toHaveCount(left);
		await expect(rows.filter({ hasText: title })).toHaveCount(0);
		if (left) await expect(pane.getByRole('heading', { level: 1 })).not.toHaveText(title);
		await page.screenshot({ path: info.outputPath(`done-${width}-${left}-left.png`), animations: 'disabled' });
	}
	await expect(aside).toHaveCount(0);
	expect(errors).toEqual([]);
});
