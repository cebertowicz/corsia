import { execFileSync } from 'node:child_process';
import path from 'node:path';
import type { APIRequestContext, Locator, Page, Request } from '@playwright/test';
import { test, expect } from '../support/test';
import { createThread, openAppPastLanding, sidebarThread } from '../support/corsia';

// What is real: the disposable mock backend, the plan service that raises the person's task, an agent's task and a
// question, the menu's read of the ask behind a plan row, and every move and settlement it sends. Nothing is mocked.

test.use({ seedPerTest: true });

const CHAT = 'Kitchen refit';
const MINE = 'Sign the bank form';
const AGENTS = 'Order the tiles';
const QUESTION = 'Choose the launch approach';
const ASIDE = ['later', 'tomorrow', 'next-week', 'pick'];
const MOVES = ['move_up', 'move_down', 'move_top'];

const root = path.resolve('..');
const env = () => ({
	...process.env, PYTHONPATH: 'backend', CORSIA_TEST_MODE: '1', CORSIA_ANALYTICS_DISABLE: '1',
	CORSIA_WORKSPACE: process.env.CORSIA_E2E_WORKSPACE!, CORSIA_STATE_DIR: process.env.CORSIA_E2E_STATE_DIR!,
});

async function seed(request: APIRequestContext): Promise<string> {
	const python = process.env.CORSIA_E2E_BACKEND_PYTHON!;
	const thread = await createThread(request, CHAT);
	execFileSync(python, ['-c', [
		'import sys, uuid',
		'from infra.database import write_transaction',
		'from plans import public',
		'thread, mine, agents = sys.argv[1:]',
		'with write_transaction(None, scope="e2e_one_task_menu") as db:',
		'    owner = db.execute("SELECT user_id, project_id FROM threads WHERE id=?", (thread,)).fetchone()',
		'    actor = public.PlanActor(thread, owner["user_id"], owner["project_id"])',
		'    plan = public.ensure_current_plan(actor=actor, db=db)["plan"]["id"]',
		'    for title, extra in ((mine, {"assignee": "user", "description": "Sign it at the branch. Already tried: signing online."}), (agents, {})):',
		'        public.mutate(plan, "add", {"title": title, "acceptance_criteria": "Done", "size": "XS", "intent": "Finish the kitchen", **extra},',
		'            actor=actor, provenance="test.one_task_menu", mutation_id=uuid.uuid4().hex, db=db)',
	].join('\n'), thread, MINE, AGENTS], { cwd: root, env: env(), timeout: 20_000 });
	execFileSync(python, [path.join(root, 'frontend/e2e/support/reply-decision.py'), thread], { cwd: root, env: env(), timeout: 20_000 });
	return thread;
}

/** The agent moves the task it gave the person to its plan's Later, as its own plan call does. */
function agentSetsAside(thread: string, title: string): void {
	execFileSync(process.env.CORSIA_E2E_BACKEND_PYTHON!, ['-c', [
		'import sys, uuid',
		'from infra.database import write_transaction',
		'from plans import public',
		'thread, title = sys.argv[1:]',
		'with write_transaction(None, scope="e2e_one_task_menu") as db:',
		'    owner = db.execute("SELECT user_id, project_id FROM threads WHERE id=?", (thread,)).fetchone()',
		'    actor = public.PlanActor(thread, owner["user_id"], owner["project_id"])',
		'    plan = public.ensure_current_plan(actor=actor, db=db)["plan"]["id"]',
		'    node = db.execute("SELECT id, revision FROM plan_nodes WHERE plan_id=? AND title=?", (plan, title)).fetchone()',
		'    public.mutate(plan, "edit", {"node_id": node["id"], "expected_revision": node["revision"], "later": True, "reason": "Waits for the tiles"},',
		'        actor=actor, provenance="test.one_task_menu", mutation_id=uuid.uuid4().hex, db=db)',
	].join('\n'), thread, title], { cwd: root, env: env(), timeout: 20_000 });
}

/** The open menu's item ids, one list per group. */
const groups = (page: Page) => page.getByRole('menu').locator('[role="menuitem"], [role="separator"]').evaluateAll((all) =>
	all.reduce<string[][]>((lists, el) => {
		if (el.getAttribute('role') === 'separator') lists.push([]);
		else lists.at(-1)!.push((el as HTMLElement).dataset.menuId!);
		return lists;
	}, [[]]));

for (const phone of [false, true]) test.describe(phone ? 'phone' : 'desktop', () => {
	test.use(phone
		? { viewport: { width: 393, height: 852 }, hasTouch: true, isMobile: true }
		: { viewport: { width: 1440, height: 900 } });

	const press = (target: Locator) => (phone ? target.tap() : target.click());

	/** The page's own server reads that are still out. */
	const loading = new Set<Request>();
	test.beforeEach(({ page }) => {
		loading.clear();
		page.on('request', (sent) => { if (sent.url().includes('/api/')) loading.add(sent); });
		page.on('requestfinished', (sent) => { loading.delete(sent); });
		page.on('requestfailed', (sent) => { loading.delete(sent); });
	});

	/**
	 * Right-click, or press and hold on a phone. On the plan, a menu whose read is slow opens without Back to Today, by
	 * design, so the page's own loads finish first: beside them, on a busy machine, that read can be slow.
	 */
	async function openMenu(page: Page, target: Locator) {
		await expect.poll(() => [...loading].map((sent) => new URL(sent.url()).pathname), { timeout: 30_000 }).toEqual([]);
		if (phone) {
			// A trial tap waits until the row has stopped moving, as Later slides open.
			await target.tap({ trial: true });
			const box = (await target.boundingBox())!;
			const point = { x: box.x + 90, y: box.y + box.height / 2 };
			const cdp = await page.context().newCDPSession(page);
			await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [point] });
			await expect(page.getByRole('menu')).toBeVisible();
			await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
		} else await target.click({ button: 'right', position: { x: 90, y: 12 } });
		await expect(page.getByRole('menu')).toBeVisible();
	}
	async function closeMenu(page: Page) {
		if (phone) await page.touchscreen.tap(4, 848);
		else await page.keyboard.press('Escape');
		await expect(page.getByRole('menu')).toHaveCount(0);
	}
	const choose = (page: Page, name: string) => press(page.getByRole('menuitem', { name, exact: true }));

	const inActivity = (page: Page, title: string) => page.locator('[data-activity-row]').filter({ hasText: title });
	const onPlan = (page: Page, title: string) => page.locator('.tree-row').filter({ hasText: title }).first();

	async function toActivity(page: Page) {
		await openAppPastLanding(page);
		if (phone) await press(page.getByRole('button', { name: 'Toggle sidebar' }));
		await press(page.getByRole('navigation', { name: 'Global' }).getByRole('button', { name: 'Activity' }));
		await expect(inActivity(page, QUESTION)).toBeVisible();
	}
	async function toPlan(page: Page) {
		await openAppPastLanding(page);
		if (phone) await press(page.getByRole('button', { name: 'Toggle sidebar' }));
		await press(sidebarThread(page, CHAT));
		if (phone) await press(page.getByRole('button', { name: /^Open plan —/ }));
		await expect(onPlan(page, AGENTS)).toBeVisible();
	}

	test('a task that waits on you offers the same actions in Activity and on its plan', async ({ page, request }, info) => {
		test.skip(process.env.CORSIA_E2E_MOCK !== '1' || info.project.name !== 'chromium-desktop');
		test.setTimeout(240_000);
		const errors: string[] = [];
		page.on('pageerror', (error) => errors.push(error.message));
		const shot = async (name: string) => {
			await page.waitForTimeout(400);
			await page.screenshot({ path: info.outputPath(`${name}.png`) });
		};
		await seed(request);

		// In Activity: set aside, then finish. A question is finished by its answer, so it has no Done.
		await toActivity(page);
		await openMenu(page, inActivity(page, MINE));
		expect(await groups(page)).toEqual([ASIDE, ['mark_done', 'close_node']]);
		await shot('activity-task');
		await closeMenu(page);
		await openMenu(page, inActivity(page, QUESTION));
		expect(await groups(page)).toEqual([ASIDE, ['close_node']]);
		await shot('activity-question');
		await closeMenu(page);

		// On the plan: the same two groups, with the plan's own between them.
		await toPlan(page);
		await openMenu(page, onPlan(page, MINE));
		expect(await groups(page)).toEqual([ASIDE, MOVES, ['mark_done', 'close_node']]);
		await shot('plan-task');
		await closeMenu(page);
		await openMenu(page, onPlan(page, AGENTS));
		expect(await groups(page)).toEqual([[...MOVES, 'pause_node'], ['mark_done', 'close_node']]);
		await shot('plan-agents-task');
		await closeMenu(page);

		// Set aside from the plan: Activity shows it in Later, and both menus offer the way back.
		await openMenu(page, onPlan(page, MINE));
		await choose(page, 'Later');
		await expect(page.getByText('Set aside', { exact: true }).last()).toBeVisible();
		await shot('plan-set-aside');
		await openMenu(page, onPlan(page, MINE));
		expect(await groups(page)).toEqual([['today', ...ASIDE], MOVES, ['mark_done', 'close_node']]);
		await closeMenu(page);
		await toActivity(page);
		await expect(inActivity(page, MINE)).toHaveCount(0);
		await press(page.getByRole('button', { name: 'Show 1 later items' }));
		await openMenu(page, inActivity(page, MINE));
		expect(await groups(page)).toEqual([['today', ...ASIDE], ['mark_done', 'close_node']]);
		await shot('activity-in-later');

		// Back from Activity: the plan's menu follows.
		await choose(page, 'Back to Today');
		await expect(page.getByRole('button', { name: 'Show 1 later items' })).toHaveCount(0);
		await toPlan(page);
		await openMenu(page, onPlan(page, MINE));
		expect((await groups(page))[0]).toEqual(ASIDE);
		await closeMenu(page);

		// Finished from Activity's row menu, it leaves Activity and closes on the plan.
		await toActivity(page);
		await openMenu(page, inActivity(page, MINE));
		await choose(page, 'Done');
		await expect(inActivity(page, MINE)).toHaveCount(0);
		await openMenu(page, inActivity(page, QUESTION));
		await choose(page, 'Won’t do');
		await expect(inActivity(page, QUESTION)).toHaveCount(0);
		await shot('activity-finished');
		// The last row took focus with it; once its exit has played, focus is still in Activity, not on the page.
		expect(await page.evaluate(() => Boolean(document.activeElement?.closest('#activity-panel')))).toBe(true);
		expect(errors).toEqual([]);
	});

	test('a task its agent set aside offers Back to Today in both menus, and coming back shows in both', async ({ page, request }, info) => {
		test.skip(process.env.CORSIA_E2E_MOCK !== '1' || info.project.name !== 'chromium-desktop');
		test.setTimeout(240_000);
		agentSetsAside(await seed(request), MINE);
		const shot = (name: string) => page.screenshot({ path: info.outputPath(`${name}.png`), animations: 'disabled' });
		/** The plan keeps the task in its own Later, wherever the person puts the ask. */
		const openOnPlan = async () => {
			await toPlan(page);
			await press(page.getByRole('button', { name: 'Show 1 later tasks' }));
			await openMenu(page, onPlan(page, MINE));
			return groups(page);
		};

		await toActivity(page);
		await expect(inActivity(page, MINE)).toHaveCount(0);
		await press(page.getByRole('button', { name: 'Show 1 later items' }));
		await openMenu(page, inActivity(page, MINE));
		expect(await groups(page)).toEqual([['today', ...ASIDE], ['mark_done', 'close_node']]);
		await shot('agent-later-activity');
		await closeMenu(page);

		const parked = await openOnPlan();
		expect([parked[0], parked.at(-1)]).toEqual([['today', ...ASIDE], ['mark_done', 'close_node']]);
		expect(parked.flat()).not.toContain('pause_node');
		await shot('agent-later-plan');
		await choose(page, 'Back to Today');
		await expect(page.getByRole('menu')).toHaveCount(0);
		await expect(page.getByText('Back to Today', { exact: true }).last()).toBeVisible();

		await toActivity(page);
		await openMenu(page, inActivity(page, MINE));
		expect(await groups(page)).toEqual([ASIDE, ['mark_done', 'close_node']]);
		await closeMenu(page);

		const back = await openOnPlan();
		expect(back[0]).toEqual(ASIDE);
		expect(back.flat()).not.toContain('pause_node');
		await shot('agent-later-back-plan');
	});
});
