import { execFile } from 'node:child_process';
import { resolve } from 'node:path';
import { promisify } from 'node:util';
import { test, expect } from '../support/test';
import type { APIRequestContext, Page } from '@playwright/test';
import { createSession, openAppPastLanding, TEST_TOKEN } from '../support/corsia';

// What is real: the disposable mock backend, the plan service that raises the person's tasks (one dated ahead by its
// asker), the Activity read, the set-aside menu's writes to /api/attention/places, and the reload that reads them back.
// Nothing on the page is mocked.

test.use({ seedPerTest: true });

const run = promisify(execFile);
const PLAIN = 'Sign the bank form';
const STAYS = 'Call the venue';
const DATED = 'Renew the permit';

/** Raises three of the person's tasks on the thread's plan through the plan service, as an agent would. */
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
		'with write_transaction(None, scope="e2e_later_pile") as db:',
		'    owner = db.execute("SELECT user_id, project_id FROM threads WHERE id=?", (thread,)).fetchone()',
		'    actor = public.PlanActor(thread, owner["user_id"], owner["project_id"])',
		'    plan = public.ensure_current_plan(actor=actor, db=db)["plan"]["id"]',
		'    for title, extra in ((sys.argv[2], {}), (sys.argv[3], {}), (sys.argv[4], {"due": "2099-01-05"})):',
		'        public.mutate(plan, "add", {"title": title, "acceptance_criteria": "Done", "size": "XS", "assignee": "user",',
		'            "intent": "Finish the errand", "description": "Do it in person. Already tried: doing it online.", **extra},',
		'            actor=actor, provenance="test.later_pile", mutation_id=uuid.uuid4().hex, db=db)',
	].join('\n'), thread, PLAIN, STAYS, DATED], {
		cwd: resolve('..', 'backend'),
		env: { ...process.env, CORSIA_WORKSPACE: workspace, CORSIA_STATE_DIR: state, CORSIA_TEST_MODE: '1', CORSIA_ANALYTICS_DISABLE: '1' },
		timeout: 15_000,
	});
}

type Row = { title: string; place: string; place_reason: { by: string; reason: string; date?: string } | null };

/** The server's own read, beside what the page shows. */
async function served(request: APIRequestContext, title: string): Promise<Row> {
	const response = await request.get('/api/attention/queue', { params: { token: TEST_TOKEN, view: 'activity' } });
	expect(response.ok()).toBeTruthy();
	const rows = (await response.json()).items as Row[];
	return rows.find((row) => row.title === title)!;
}

const row = (page: Page, title: string) => page.locator('[data-activity-row]').filter({ hasText: title });
const laterToggle = (page: Page) => page.getByRole('button', { name: /^Show \d+ later items$|^Collapse later items$/ });

async function openActivity(page: Page) {
	await page.getByRole('navigation', { name: 'Global' }).getByRole('button', { name: 'Activity' }).click();
	await expect(row(page, STAYS)).toBeVisible();
}

async function setAside(page: Page, title: string, choice: string) {
	await row(page, title).hover();
	// The row's own button (the open item's header carries one with the same name).
	await page.getByRole('tabpanel', { name: /Your tasks/ }).getByRole('button', { name: `Set aside ${title}` }).click();
	await page.getByRole('menuitem', { name: new RegExp(`^${choice}`) }).click();
}

async function reload(page: Page) {
	await page.reload();
	await openActivity(page);
}

test('a task set aside, dated and brought back stays where it was put across a reload', async ({ page, request }, info) => {
	test.skip(process.env.CORSIA_E2E_MOCK !== '1' || info.project.name !== 'chromium-desktop');
	test.setTimeout(180_000);
	await page.setViewportSize({ width: 1440, height: 900 });
	const thread = await createSession(request, 'Errands');
	await raiseTasks(thread);
	await openAppPastLanding(page);
	await openActivity(page);

	// The asker's date puts its task in Later, folded with its count; Today holds the other two.
	expect(await served(request, DATED)).toMatchObject({ place: 'later', place_reason: { by: 'asker', reason: 'due', date: '2099-01-05' } });
	await expect(laterToggle(page)).toHaveAccessibleName('Show 1 later items');
	await expect(row(page, DATED)).toHaveCount(0);
	await laterToggle(page).click();
	await expect(row(page, DATED)).toContainText(/Due /);

	// Place: Later. The line says where it went, and the server holds it there after a reload.
	await setAside(page, PLAIN, 'Later');
	await expect(page.getByText('Set aside', { exact: true }).last()).toBeVisible();
	await expect.poll(async () => (await served(request, PLAIN)).place_reason).toEqual({ by: 'person', reason: 'set_aside' });
	await reload(page);
	await expect(laterToggle(page)).toHaveAccessibleName('Show 2 later items');
	await expect(row(page, PLAIN)).toHaveCount(0);
	await laterToggle(page).click();
	await expect(row(page, PLAIN)).toContainText('Set aside by you');

	// Date: Next week, from the row in Later.
	await setAside(page, PLAIN, 'Next week');
	await expect.poll(async () => (await served(request, PLAIN)).place_reason?.reason).toBe('until');
	const day = (await served(request, PLAIN)).place_reason!.date!;
	expect(day > new Date().toISOString().slice(0, 10)).toBe(true);
	await reload(page);
	await laterToggle(page).click();
	await expect(row(page, PLAIN)).toContainText('Set aside by you until');

	// Bring back: Back to Today, and it is in Today after a reload with Later down to the dated task.
	await setAside(page, PLAIN, 'Back to Today');
	await expect.poll(async () => (await served(request, PLAIN)).place).toBe('today');
	await reload(page);
	await expect(row(page, PLAIN)).toBeVisible();
	await expect(row(page, PLAIN)).not.toContainText('Set aside');
	await expect(laterToggle(page)).toHaveAccessibleName('Show 1 later items');
	await page.screenshot({ path: info.outputPath('brought-back.png'), animations: 'disabled' });
});
