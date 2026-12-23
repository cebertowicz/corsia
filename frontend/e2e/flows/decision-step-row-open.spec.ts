/**
 * Pressing Open on a decision's own plan step row opens that decision, not the plan's top one.
 *
 * The real app on the disposable mock E2E instance: a real thread, two decisions raised through the plan service,
 * the real plan read and attention queue. Nothing on the page is mocked. Run through `scripts/e2e-local` in mock mode.
 * Frames go to STEP_ROW_OPEN_OUT; without it the spec asserts and writes nothing into the checkout.
 */
import { execFile } from 'node:child_process';
import path from 'node:path';
import { promisify } from 'node:util';
import { expect, test } from '../support/test';
import type { APIRequestContext, Page } from '@playwright/test';
import { chatComposer, createThread, openAppPastLanding } from '../support/corsia';

const run = promisify(execFile);
const OUT = process.env.STEP_ROW_OPEN_OUT;
const LANE = 'Meetup lane';
const VENUE = 'Which venue for the spring meetup?';
const CATERER = 'Which caterer for the spring meetup?';

test.use({ seedPerTest: true });
test.beforeEach(({}, info) => test.skip(
	process.env.CORSIA_E2E_MOCK !== '1' || info.project.name !== 'chromium-desktop',
	'needs the disposable mock instance; the cases set their own viewports',
));

/** Two steps of the thread's plan, each waiting on its own decision, raised in this order. */
async function raise(threadId: string): Promise<void> {
	const python = process.env.CORSIA_E2E_BACKEND_PYTHON;
	const workspace = process.env.CORSIA_E2E_WORKSPACE;
	const state = process.env.CORSIA_E2E_STATE_DIR;
	if (!python || !workspace || !state) throw new Error('requires the disposable e2e-local environment');
	await run(python, ['-c', [
		'import sys, uuid',
		'from infra.database import write_transaction',
		'from plans import public, decisions',
		'thread = sys.argv[1]',
		'with write_transaction(None, scope="e2e_step_row_open") as db:',
		'    owner = db.execute("SELECT user_id, project_id FROM threads WHERE id=?", (thread,)).fetchone()',
		'    actor = public.PlanActor(thread, owner["user_id"], owner["project_id"])',
		'    plan = public.ensure_current_plan(actor=actor, db=db)["plan"]["id"]',
		'    for step, title in (("Book the room", sys.argv[2]), ("Book the food", sys.argv[3])):',
		'        public.mutate(plan, "add", {"title": step, "acceptance_criteria": "Booked", "size": "XS", "intent": "Plan the meetup"},',
		'            actor=actor, provenance="test.step_row_open", mutation_id=uuid.uuid4().hex, db=db)',
		'        node = db.execute("SELECT id FROM plan_nodes WHERE plan_id=? AND title=?", (plan, step)).fetchone()["id"]',
		'        decisions.raise_offer(db, plan_id=plan, source_node_id=node, provenance="test.step_row_open", content={',
		'            "title": title, "context": "It is needed before the invitations go out.", "tradeoff": "Cost against room.",',
		'            "recommendation": "B", "rationale": "It is the only one free that week.", "other_enabled": True,',
		'            "options": [{"id": "A", "label": "First choice"}, {"id": "B", "label": "Riverside hall"}]})',
	].join('\n'), threadId, VENUE, CATERER], {
		cwd: path.resolve('..', 'backend'),
		env: { ...process.env, CORSIA_WORKSPACE: workspace, CORSIA_STATE_DIR: state, CORSIA_TEST_MODE: '1', CORSIA_ANALYTICS_DISABLE: '1' },
		timeout: 20_000,
	});
}

async function shot(page: Page, name: string): Promise<void> {
	if (!OUT) return;
	await page.waitForTimeout(400);
	await page.screenshot({ path: path.join(OUT, `${name}.png`), animations: 'disabled' });
}

const stepOpen = (page: Page, title: string) => page.getByRole('button', { name: `Open the review item for ${title}` });

/** The lane, open at desktop width, with both decisions raised. Returns the page errors seen from here on. */
async function laneWithTwoDecisions(page: Page, request: APIRequestContext): Promise<string[]> {
	const errors: string[] = [];
	page.on('pageerror', (error) => errors.push(error.message));
	await page.setViewportSize({ width: 1440, height: 900 });
	await raise(await createThread(request, LANE));
	await openAppPastLanding(page);
	await page.locator('aside.sidebar').getByText(LANE, { exact: true }).first().click({ timeout: 10_000 });
	await expect(chatComposer(page)).toBeVisible({ timeout: 20_000 });
	return errors;
}

test('Open on a decision step row opens that decision @surface:plans', async ({ page, request }) => {
	test.setTimeout(180_000);
	const errors = await laneWithTwoDecisions(page, request);
	// The second step's row, so the pressed decision is not the one the count would open.
	const openers = page.getByRole('button', { name: /^Open the review item for Which / });
	await expect(openers).toHaveCount(2, { timeout: 30_000 });
	await expect(openers.nth(1)).toHaveAccessibleName(`Open the review item for ${CATERER}`);
	const reads: string[] = [];
	page.on('request', (request) => { if (request.url().includes('/api/attention/decisions/')) reads.push(request.url()); });

	await stepOpen(page, CATERER).click();

	await expect(page.getByRole('tab', { name: CATERER, selected: true })).toBeVisible({ timeout: 20_000 });
	await expect(page.getByRole('heading', { name: CATERER })).toBeFocused();
	await expect(page.getByRole('button', { name: 'Answer', exact: true })).toBeVisible();
	// The press read nothing; the tab read its own decision, once.
	expect(reads).toHaveLength(1);
	await expect(chatComposer(page)).toBeVisible();
	await expect(page.getByRole('tab', { name: VENUE })).toHaveCount(0);
	await expect(page.locator('[data-activity-row]')).toHaveCount(0);
	await shot(page, 'after-second-row-1440');

	await stepOpen(page, VENUE).click();

	await expect(page.getByRole('tab', { name: VENUE, selected: true })).toBeVisible({ timeout: 20_000 });
	await expect(page.getByRole('heading', { name: VENUE })).toBeFocused();
	await expect(page.locator('[data-activity-row]')).toHaveCount(0);

	await page.getByRole('button', { name: 'Pause', exact: true }).click();
	await expect(page.getByRole('button', { name: 'Resume', exact: true })).toBeVisible();
	await stepOpen(page, CATERER).click();
	await expect(page.getByRole('heading', { name: CATERER })).toBeVisible();
	await shot(page, 'paused-decision-1440');
	await page.getByLabel('Riverside hall').check();
	await page.getByRole('button', { name: 'Answer', exact: true }).click();
	await expect(page.getByRole('region', { name: 'Decision answered' })).toBeVisible();
	expect(errors).toEqual([]);
});

test('a step row whose decision cannot be read, or no longer waits, says so in its tab @surface:plans', async ({ page, request }) => {
	test.setTimeout(180_000);
	const errors = await laneWithTwoDecisions(page, request);
	await expect(page.getByRole('button', { name: /^Open the review item for Which / })).toHaveCount(2, { timeout: 30_000 });
	const read = '**/api/attention/decisions/*';

	await page.route(read, (route) => route.fulfill({ status: 500, contentType: 'application/json', body: '{}' }));
	await stepOpen(page, CATERER).click();
	await expect(page.getByRole('tab', { name: CATERER, selected: true })).toBeVisible({ timeout: 20_000 });
	await expect(page.getByText('This decision couldn’t load. Try again.')).toBeVisible();
	await shot(page, 'unreadable-1440');
	await page.unroute(read);
	await page.getByRole('button', { name: 'Retry', exact: true }).click();
	await expect(page.getByRole('heading', { name: CATERER })).toBeVisible();

	await page.route(read, (route) => route.fulfill({ status: 200, contentType: 'application/json', body: 'null' }));
	await stepOpen(page, VENUE).click();
	await expect(page.getByRole('tab', { name: VENUE, selected: true })).toBeVisible({ timeout: 20_000 });
	await expect(page.getByText('This decision no longer needs you.')).toBeVisible();
	await expect(page.locator('[data-activity-row]')).toHaveCount(0);
	await shot(page, 'gone-1440');
	expect(errors).toEqual([]);
});

test('the same press in a phone’s plan drawer opens that decision @surface:plans', async ({ page, request }) => {
	test.setTimeout(180_000);
	const errors = await laneWithTwoDecisions(page, request);
	await page.setViewportSize({ width: 393, height: 852 });
	// A phone keeps its plan in a drawer over the chat.
	await page.getByRole('button', { name: /^Open plan —/ }).click();

	await stepOpen(page, CATERER).click({ timeout: 30_000 });

	// A phone's tab strip names its kinds, not the decision's title, so the decision is proved by what it shows.
	await expect(page.getByRole('heading', { name: CATERER })).toBeFocused({ timeout: 20_000 });
	await expect(page.getByRole('heading', { name: VENUE })).toHaveCount(0);
	await expect(page.getByRole('dialog')).toHaveCount(0, { timeout: 20_000 });
	await expect(page.locator('[data-activity-row]')).toHaveCount(0);
	await shot(page, 'after-second-row-393');
	// The decision occupies the phone screen; return to chat to reach its plan.
	await page.getByRole('button', { name: /^Chat(?: · Needs you)?$/ }).click();
	await page.getByRole('button', { name: /^Open plan —/ }).click();
	await page.getByRole('button', { name: 'Pause', exact: true }).click();
	await expect(page.getByRole('button', { name: 'Resume', exact: true })).toBeVisible();
	await stepOpen(page, CATERER).click();
	await expect(page.getByRole('heading', { name: CATERER })).toBeVisible();
	await shot(page, 'paused-decision-393');
	await page.getByLabel('Riverside hall').check();
	await page.getByRole('button', { name: 'Answer', exact: true }).click();
	await expect(page.getByRole('region', { name: 'Decision answered' })).toBeVisible();
	expect(errors).toEqual([]);
});
