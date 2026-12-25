/**
 * A decision the person opens from a lane's plan pane opens as a tab in that lane, beside the chat it came from,
 * instead of switching the app to Activity.
 *
 * The real app on the disposable mock E2E instance: a real thread, and the conductor's real plan envelope used as
 * the template. The plan read and the attention queue are supplied at the wire shape the pane reads, because a mock
 * instance holds no raised decision; the leaf opens on the row the pane's press just read. Run through `scripts/e2e-local` in mock mode.
 * Frames go to DECISION_IN_LANE_OUT; without it the spec asserts and writes nothing into the checkout.
 */
import { execSync } from 'node:child_process';
import path from 'node:path';
import { expect, test } from '../support/test';
import type { APIRequestContext, Page } from '@playwright/test';
import { chatComposer, createThread, openAppPastLanding, TEST_TOKEN } from '../support/corsia';

process.env.TZ = 'America/Los_Angeles';

const OUT = process.env.DECISION_IN_LANE_OUT;
const LANE = 'Meetup lane';
const TITLE = 'Which venue for the spring meetup?';
const EXTERNAL_ID = 'decision-venue';
const HEAD = execSync('git rev-parse --short=7 HEAD', { encoding: 'utf8' }).trim();

test.use({ seedPerTest: true });
test.beforeEach(({}, info) => test.skip(info.project.name === 'chromium-mobile', 'the frames set their own viewports on the desktop project'));

/** The decision as the plan pane reads it: one row, from this lane, with three options. */
function detail(threadId: string) {
	const source = { thread_id: threadId, thread_label: LANE, project_id: null, project_label: null, parent_reviewed: false };
	return {
		id: EXTERNAL_ID, plan_id: `plan-${threadId}`, node_id: 'node-venue', source_node_id: 'node-source', thread_id: threadId,
		title: TITLE, context: 'The spring meetup needs a room before the invitations go out.', tradeoff: '', pick: 'one',
		recommendation: 'B', rationale: 'It is the only room open the week we want.', other_enabled: true,
		options: [
			{ id: 'A', label: 'Community library', detail: 'Free, seats thirty, closes at eight.' },
			{ id: 'B', label: 'Riverside hall', detail: 'Cheap, seats sixty, open until ten.' },
			{ id: 'C', label: 'Cafe on Fifth', detail: 'Walkable, seats twenty, no projector.' },
		],
		order_key: 0, revision: 3, raised_at: '2026-12-17T18:00:00Z', source,
	};
}

/** The pane's own view of the queue: the item this lane is waiting on, and nothing once it is answered. */
function paneQueue(threadId: string, answered: () => boolean) {
	const items = answered()
		? []
		: [{ external_id: EXTERNAL_ID, renderer: 'decision', detail: detail(threadId) }];
	return { current: null, count: items.length, items };
}

/** The conductor's real plan envelope, re-pointed at this lane and holding one open task. */
async function planFor(request: APIRequestContext, threadId: string) {
	const conductor = await (await request.get(`/api/corsia-agent?token=${TEST_TOKEN}`)).json();
	const res = await request.get(`/api/plans/operator/threads/${conductor.target.thread_id}`, {
		headers: { Authorization: `Bearer ${TEST_TOKEN}` },
	});
	expect(res.ok(), 'the conductor’s own plan is the template').toBeTruthy();
	const envelope = await res.json();
	const entry = envelope.plans[0];
	entry.plan = { ...entry.plan, id: `plan-${threadId}`, owner_id: threadId };
	entry.owner = { label: LANE, project_id: null, thread_id: threadId };
	entry.nodes = [{ ...entry.nodes[0], id: 'node-source', title: 'Book the room' }];
	entry.current_node_ids = ['node-source'];
	entry.next_node_ids = [];
	entry.root_count = 1;
	entry.progress = { ...entry.progress, done: 0, total: 1, open: 1, open_above: 1 };
	entry.attention = { awaiting_count: 1 };
	envelope.target = { kind: 'thread', id: threadId, label: LANE };
	return envelope;
}

async function shot(page: Page, name: string) {
	if (!OUT) return;
	await page.waitForTimeout(400);
	await page.screenshot({ path: path.join(OUT, `${name}-${HEAD}.png`), animations: 'disabled' });
}

async function view(page: Page, width: number, height: number, scheme: 'light' | 'dark') {
	await page.setViewportSize({ width, height });
	await page.emulateMedia({ colorScheme: scheme, reducedMotion: 'reduce' });
	await page.waitForTimeout(600);
}

/** The build on screen is the commit being proved, from a checkout with nothing uncommitted. */
async function expectBuildStamp(page: Page) {
	expect(
		execSync('git status --porcelain', { encoding: 'utf8' }).trim(),
		'the checkout is clean, so the build stamp carries no dirty mark',
	).toBe('');
	await expect
		.poll(async () => (await page.locator('.version-overlay').textContent()) ?? '', { timeout: 20_000 })
		.toMatch(new RegExp(`^b ${HEAD} · f ${HEAD} · \\d\\d:\\d\\d$`));
}

/**
 * The lane, open, with its plan pane showing the decision as a row. It boots at a width where the chat list is
 * reachable, so a caller that wants a narrower frame switches after the lane is open.
 */
async function laneWithADecision(page: Page, request: APIRequestContext, answered: () => boolean = () => false) {
	await view(page, 1440, 900, 'light');
	const threadId = await createThread(request, LANE);
	const envelope = await planFor(request, threadId);
	await page.route(new RegExp(`/api/plans/operator/threads/${threadId}(\\?.*)?$`), (route) => route.fulfill({ json: envelope }));
	await page.route('**/api/attention/queue**', (route) => route.fulfill({ json: paneQueue(threadId, answered) }));
	await openAppPastLanding(page);
	await page.locator('aside.sidebar').getByText(LANE, { exact: true }).first().click({ timeout: 10_000 });
	await expect(chatComposer(page)).toBeVisible({ timeout: 20_000 });
	// The pane's rows read the queue the app itself reads when a decision control is pressed. A mock instance holds
	// no raised decision, so that read is driven here rather than waited for; the press is what this spec proves.
	await page.evaluate(async () => {
		const { reload } = await import('/src/lib/stores/attentionQueueState.svelte.ts');
		await reload();
	});
	const row = page.locator('.decision-row').filter({ hasText: TITLE });
	await expect(row).toBeVisible({ timeout: 20_000 });
	return { threadId, row };
}

test('a decision opens as a tab in the lane that raised it @surface:plans', async ({ page, request }) => {
	test.setTimeout(180_000);
	const { row } = await laneWithADecision(page, request);
	await expectBuildStamp(page);
	await shot(page, 'before-press');

	await row.click();

	// The decision is a tab in this lane's pane, and the chat it came from is still here.
	await expect(page.getByRole('tab', { name: TITLE })).toBeVisible({ timeout: 20_000 });
	await expect(page.getByRole('heading', { name: TITLE })).toBeVisible();
	// Focus went with the press: the decision's heading holds it, so a keyboard or screen reader starts there.
	await expect(page.getByRole('heading', { name: TITLE })).toBeFocused();
	await expect(page.getByRole('radio', { name: 'Riverside hall' })).toBeVisible();
	await expect(chatComposer(page)).toBeVisible();
	// The lane's own document tabs are untouched by a decision opening beside them.
	await shot(page, 'after-open');
});

test('the same press on a phone shows the decision in the lane, not in Activity @surface:plans', async ({ page, request }) => {
	test.setTimeout(180_000);
	const { row } = await laneWithADecision(page, request);
	await view(page, 393, 852, 'dark');
	// A phone keeps its plan in a drawer over the chat.
	await page.getByRole('button', { name: /^Open plan —/ }).click();
	await row.click();

	// A phone's tab strip names its kinds, not the file's title, so the decision is proved by what it shows.
	await expect(page.getByRole('heading', { name: TITLE })).toBeVisible({ timeout: 20_000 });
	// The sheet stepped away first, and focus went on to the decision it opened.
	await expect(page.getByRole('heading', { name: TITLE })).toBeFocused();
	await expect(page.getByRole('radio', { name: /Riverside hall/ })).toBeVisible();
	// The lane's own chat is still the surface behind it: its header, in the main surface, not Activity.
	await expect(page.locator('main.main').getByText(LANE, { exact: true }).first()).toBeVisible();
	// The drawer stepped aside, the way it does for a child chat, so the decision shows whole.
	await expect(page.getByRole('dialog')).toHaveCount(0, { timeout: 20_000 });
	await shot(page, 'after-open-phone-dark');
	await view(page, 393, 852, 'light');
	await shot(page, 'after-open-phone-light');
});

test('answering it in the lane leaves the receipt there @surface:plans', async ({ page, request }) => {
	test.setTimeout(180_000);
	let answered = false;
	const { row } = await laneWithADecision(page, request, () => answered);
	await row.click();
	await expect(page.getByRole('tab', { name: TITLE })).toBeVisible({ timeout: 20_000 });

	await page.route('**/api/plans/decisions/*/answer', (route) => {
		answered = true;
		return route.fulfill({ json: {} });
	});
	await page.getByRole('radio', { name: 'Riverside hall' }).check();
	await page.getByRole('button', { name: 'Answer', exact: true }).click();

	await expect(page.getByRole('region', { name: 'Decision answered' })).toBeVisible({ timeout: 20_000 });
	await expect(page.getByText('Answered: Riverside hall.')).toBeVisible();
	// The receipt replaced the ask, so its Close tab, the next thing to do, holds focus.
	await expect(page.getByRole('button', { name: 'Close tab' })).toBeFocused();
	// Answering re-read the queue the plan pane's rows read, so the settled decision is no longer offered there.
	await expect(row).toBeHidden({ timeout: 20_000 });
	await shot(page, 'after-answered');

	// Its row is gone, so closing hands focus to the next opener the lane still shows: the count, else the composer.
	await page.getByRole('button', { name: 'Close tab' }).click();
	await expect(page.getByRole('tab', { name: TITLE })).toHaveCount(0);
	await expect
		.poll(() => page.evaluate(() => document.activeElement?.matches('[data-decision-count], [role="textbox"][aria-label="Message CORSIA"]') ?? false))
		.toBe(true);
});

test('a status notice arriving over an open decision leaves its words where they were @surface:plans', async ({ page, request }) => {
	test.setTimeout(180_000);
	let restarting = false;
	await page.route('**/api/system/drain*', (route) => route.fulfill({ json: restarting ? { active: true, reason: 'restart', activeTurns: 1 } : { active: false } }));
	const { row } = await laneWithADecision(page, request);
	await row.click();
	const option = page.getByText('Riverside hall', { exact: true });
	await expect(option).toBeVisible({ timeout: 20_000 });
	const notice = page.locator('.status-notices .notice.restart');
	const readRestart = () => page.evaluate(async () => {
		const { refreshDrainStatus } = await import('/src/lib/stores/connection.ts');
		await refreshDrainStatus();
	});

	// Reduce Motion gives everything a near-zero transition, which can hold a height back for a frame, so both are read.
	const cases = [[1440, 900], [393, 852]].flatMap(([width, height]) => (['reduce', 'no-preference'] as const).map((motion) => ({ width, height, motion })));
	for (const { width, height, motion } of cases) {
		await view(page, width, height, 'light');
		await page.emulateMedia({ colorScheme: 'light', reducedMotion: motion });
		const before = (await option.boundingBox())!.y;
		restarting = true;
		await readRestart();
		await expect(notice).toBeVisible();
		await page.waitForTimeout(400);
		const box = (await notice.boundingBox())!;
		expect(Math.abs((await option.boundingBox())!.y - before), `the option stays put at ${width}, motion ${motion}`).toBeLessThan(1);
		// Beside the chat the notice ends before the pane starts. A pane that fills the window makes room for it once:
		// its own tab row starts right below, not a second notice's height down.
		const strip = (await page.locator('.decision-leaf .panel-strip').boundingBox())!;
		if (width === 1440) expect(strip.x, 'the notice covers no part of the pane').toBeGreaterThanOrEqual(box.x + box.width - 0.5);
		else expect(strip.y).toBeGreaterThanOrEqual(box.y + box.height - 0.5);
		const canvas = (await page.locator('.decision-leaf .canvas').boundingBox())!;
		expect(canvas.y - strip.y, `one notice's room at ${width}`).toBeLessThan(box.height + strip.height);
		if (motion === 'reduce') await shot(page, `notice-${width}`);
		restarting = false;
		await readRestart();
		await expect(notice).toHaveCount(0);
		await page.waitForTimeout(400);
		expect(Math.abs((await option.boundingBox())!.y - before), `and after it leaves at ${width}, motion ${motion}`).toBeLessThan(1);
	}
});
