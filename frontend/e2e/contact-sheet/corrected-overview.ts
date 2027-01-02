import { expect, type Page, type Route } from '@playwright/test';
import { countButton, FAILURE, openAndReturn, section } from '../support/corrected-mistakes-fixture';

// The overview's frames, numbered as in the design's frames brief. Each state's data is in
// support/corrected-overview-fixture.ts, all on the design's one sample.

type Breakdown = 'Cause' | 'Resolution' | 'Agent';
type Frame = {
	state: string;
	/** Days is the page's default. */
	days?: true;
	/** Shot with the page's other sections around it. */
	around?: true;
	by?: Breakdown;
	/** The breakdown groups and periods that are pressed open, by their lists' names. */
	open?: string[];
	then?: (page: Page) => Promise<void>;
};

const FAILED_GROUP = async (page: Page) => expect(section(page)).toContainText('Couldn’t load this list.');
/** The button, not the words: the first message holds the room for "Couldn’t load the chart. Retry" unseen, and a text match reads it. */
const CHART_FAILED = async (page: Page) => {
	await expect(section(page).getByRole('button', { name: 'Retry' })).toBeVisible({ timeout: 30_000 });
	await expect(section(page)).toContainText('Couldn’t load the chart. Retry');
};
const CHART_RETRYING = async (page: Page) => expect(section(page)).toContainText('Couldn’t load the chart. Trying again.');

export const overview = (page: Page) => page.getByTestId('corrected-overview');
export const trend = (page: Page) => page.getByTestId('corrected-trend');
export const groupCount = (page: Page, key: string) => overview(page).locator(`button.count[data-opener="${key}"]`);
/** Presses a breakdown's option and waits out the crossfade, while which both tables are on the page. */
export async function chooseBreakdown(page: Page, by: Breakdown) {
	await overview(page).getByRole('radio', { name: by, exact: true }).click();
	await expect(overview(page).locator('.view')).toHaveCount(1);
}
export const useGrain = (page: Page, grain: 'Days' | 'Weeks') => page.getByRole('group', { name: 'Grain' }).getByRole('button', { name: grain, exact: true }).click();
export const showPeriods = (page: Page) => trend(page).getByRole('button', { name: /^Show corrections by/ }).click();

/** Presses a group's or a period's count and waits for what it answers. */
export async function openKey(page: Page, key: string) {
	const count = section(page).locator(`button.count[data-opener="${key}"]`);
	await count.click();
	await expect(count).toHaveAttribute('aria-expanded', 'true');
	await expect(section(page).locator(`[data-list="${key}"]`).locator('li.point, [role="alert"]').first()).toBeVisible();
}

/** A chart read before, then a read that fails on coming back, with the counts still good. */
const CHART_STALE = async (page: Page) => {
	await page.route('**/corrected-mistakes/trend**', (route) => route.fulfill({ status: 500, json: FAILURE }));
	await openAndReturn(page, 'cause/not_followed' as Parameters<typeof openAndReturn>[1], 1);
	await expect(section(page)).toContainText('Couldn’t refresh.', { timeout: 30_000 });
};
const WORKFLOWS_LINE = async (page: Page) => expect(section(page).locator('.by-workflow')).toBeVisible({ timeout: 30_000 });
/** The keyboard's focus on the chosen option: an arrow out and back. */
const CONTROL_FOCUS = async (page: Page) => {
	await overview(page).getByRole('radio', { name: 'Cause', exact: true }).focus();
	await page.keyboard.press('ArrowRight');
	await page.keyboard.press('ArrowLeft');
	await expect(overview(page).getByRole('radio', { name: 'Cause', exact: true })).toBeFocused();
	await expect(overview(page).locator('.view')).toHaveCount(1);
};
/** A pressed name whose answer never comes, so the row stays on "Opening…". */
const OPENING = async (page: Page) => {
	await page.route('**/api/delegation/threads/*/status*', () => new Promise<void>(() => {}));
	await overview(page).locator('li.point .made button.link').nth(1).click();
	await expect(overview(page)).toContainText('· Opening…');
};

/** Opens the page again with the chart's first read out, brings its place into the window, and fails the read. The returned function lets the next one answer. */
async function failInWindow(page: Page) {
	const reads = '**/corrected-mistakes/trend**';
	let release = () => {};
	const held = new Promise<void>((done) => { release = done; });
	const fail = async (route: Route) => { await held; await route.fulfill({ status: 500, json: FAILURE }); };
	await page.route(reads, fail);
	await page.reload();
	await expect(overview(page)).toBeVisible({ timeout: 30_000 });
	await useGrain(page, 'Weeks');
	await trend(page).evaluate((el) => el.scrollIntoView({ block: 'end' }));
	release();
	await expect(trend(page)).toContainText('Couldn’t load the chart.');
	return () => page.unroute(reads, fail);
}

/** The alternative the design names for frame 22: the table beside the trend at 1440. A look, not a second design. */
const BESIDE = `@media (min-width: 1200px) {
	.measurement-page { max-width: none !important; }
	section.mistakes { display: grid !important; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); column-gap: var(--space-5); align-items: start; }
	section.mistakes > * { grid-column: 1 / -1; }
	section.mistakes > div:has([data-testid="corrected-overview"]) { grid-column: 1; }
	section.mistakes > div:has([data-testid="corrected-trend"]) { grid-column: 2; }
}`;

export const FRAMES: Frame[] = [
	{ state: 'ov-ideal' }, // 1
	// The same by day, the page's default; and a group opened by a press on its label.
	{ state: 'ov-ideal-days', days: true },
	{ state: 'ov-label-press', then: async (page) => { await overview(page).locator('tr[data-line="cause/not_followed"] th').click(); await expect(groupCount(page, 'cause/not_followed')).toHaveAttribute('aria-expanded', 'true'); await expect(overview(page).locator('li.point').first()).toBeVisible(); } },
	{ state: 'ov-ended', by: 'Resolution' }, // 2
	{ state: 'ov-resolution-open', by: 'Resolution', open: ['ended/none'], then: async (page) => {
		const row = section(page).locator('[data-list="ended/none"] li.point').first();
		await expect(row).toContainText('Resolution');
		await expect(row).toContainText('Not recorded.');
	} },
	{ state: 'ov-local-chats', by: 'Agent', open: ['agent/local_chats'] },
	{ state: 'ov-agent-late', then: async (page) => {
		await expect(overview(page).getByRole('heading')).toHaveText('Points sorted since Nov 30');
		await expect(overview(page).getByRole('radio', { name: 'Agent' })).toHaveCount(0);
		await expect(groupCount(page, 'cause/none')).toHaveText('1');
		await expect(trend(page).getByRole('heading')).toContainText(/Nov\s2/);
	} },
	{ state: 'ov-count-hover' }, { state: 'ov-count-press' },
	{ state: 'ov-agents', by: 'Agent' }, // 3
	{ state: 'ov-counts-open', then: async (page) => { for (const list of ['waiting', 'set_aside'] as const) { await countButton(page, list).click(); await expect(countButton(page, list)).toHaveAttribute('aria-expanded', 'true'); } } }, // 4
	{ state: 'ov-cause-open', open: ['cause/not_followed'] }, // 5, the first five
	{ state: 'ov-cause-all', open: ['cause/not_followed'], then: async (page) => { await overview(page).getByRole('button', { name: 'Show all 12' }).click(); await expect(overview(page).getByRole('button', { name: 'Show fewer' })).toBeVisible(); } }, // 5, all
	{ state: 'ov-nocause-detail' }, { state: 'ov-nocause-local' }, { state: 'ov-nocause-both' }, // 6
	{ state: 'ov-one-cause' }, // 7
	{ state: 'ov-no-answer', by: 'Resolution' }, // 8
	{ state: 'ov-local' }, { state: 'ov-local-ended', by: 'Resolution' }, { state: 'ov-local-agent', by: 'Agent' }, // 9
	{ state: 'ov-one', open: ['cause/rule_gap'] }, // 10, with its one row
	{ state: 'ov-waiting-only' }, // 11
	{ state: 'ov-set-aside-only' }, // the States table's "Only set aside"
	{ state: 'ov-empty', around: true }, // 12
	{ state: 'ov-long', open: ['cause/not_followed'] }, // 13: six points, so no "Show all"
	{ state: 'ov-19-latest', days: true, around: true }, { state: 'ov-20-latest', days: true, around: true }, { state: 'ov-19-previous', days: true, around: true }, { state: 'ov-20-previous', days: true, around: true }, // 14
	{ state: 'ov-first-week' }, { state: 'ov-no-outcomes' }, // 15
	// Beyond the design's list, for choices made where it was silent: 15 by day; a previous window with a rate of zero;
	// an ending the screen does not know; the chart's first failure, before Retry.
	{ state: 'ov-first-day', days: true },
	{ state: 'ov-zero-previous', days: true },
	{ state: 'ov-unknown-ending', by: 'Resolution', open: ['ended/other'] },
	{ state: 'ov-trend-retrying', days: true, then: CHART_RETRYING },
	{ state: 'ov-fell-before', then: showPeriods }, { state: 'ov-fell-after', then: showPeriods }, // 16
	{ state: 'ov-break-weeks' }, { state: 'ov-break-days', days: true }, // 17
	{ state: 'ov-table-open', then: async (page) => { await showPeriods(page); await openKey(page, 'week/2026-12-14'); } }, // 18
	{ state: 'ov-loading', around: true }, // 19
	// The same, by day: the space held for the trend is the unit's own.
	{ state: 'ov-loading-days', days: true, around: true },
	{ state: 'ov-trend-failed', then: CHART_FAILED },
	// The same failing while its place is in the window, which keeps its height; then offered there once it can be read.
	{ state: 'ov-trend-kept', around: true, then: async (page) => { await failInWindow(page); await CHART_FAILED(page); } },
	{ state: 'ov-trend-offered', around: true, then: async (page) => {
		const answers = await failInWindow(page);
		await answers();
		await expect(trend(page).getByRole('button', { name: 'Show the chart' })).toBeVisible({ timeout: 40_000 });
		await expect(trend(page).locator('svg[role="img"]:visible')).toHaveCount(0);
	} },
	// A group whose read fails stays closed and says so under its count, so it is pressed and not waited on to open.
	{ state: 'ov-group-failed', then: async (page) => { await groupCount(page, 'cause/not_followed').click(); await FAILED_GROUP(page); } },
	// 20: the option is gone with an agent chosen, and kept when the install has one agent.
	{ state: 'ov-agent' },
	{ state: 'ov-one-agent' },
	{ state: 'ov-whole', around: true }, // 21
	{ state: 'ov-beside', then: async (page) => { await page.addStyleTag({ content: BESIDE }); } }, // 22
	{ state: 'ov-three-figures', around: true, then: async (page) => { await showPeriods(page); await openKey(page, 'week/2026-12-14'); } }, // 23
	// After the frames. 17 above holds the break through `breaks`, and on Weeks the sentence for a break inside the latest window.
	{ state: 'ov-break-inside-days', days: true }, { state: 'ov-break-under20' },
	// The same Dec 16 break on Weeks: counted from the week's Monday, so the sentence names both days.
	{ state: 'ov-break-inside-weeks' },
	{ state: 'ov-since-midweek', then: showPeriods },
	{ state: 'ov-trend-refresh-failed', open: ['cause/not_followed'], then: CHART_STALE },
	// A switch of Days or Weeks whose read fails: the chart by week stays, under its own heading.
	{ state: 'ov-switch-failed', then: async (page) => { await page.route('**/corrected-mistakes/trend**', (route) => route.fulfill({ status: 500, json: FAILURE })); await useGrain(page, 'Days'); await expect(section(page)).toContainText('Couldn’t refresh.', { timeout: 30_000 }); } },
	{ state: 'ov-workflows-line', around: true, then: WORKFLOWS_LINE },
	{ state: 'ov-workflows-line-open', around: true, then: async (page) => { await showPeriods(page); await WORKFLOWS_LINE(page); } },
	{ state: 'ov-control-focus', then: CONTROL_FOCUS },
	// Rows of the States table that had no frame.
	{ state: 'ov-mostly-local' },
	{ state: 'ov-ending-unmatched', by: 'Resolution', open: ['ended/workflow', 'ended/lesson'] },
	{ state: 'ov-opening', open: ['cause/not_followed'], then: OPENING },
	{ state: 'ov-thousand', open: ['cause/not_followed'] },
];

export const overviewStates = FRAMES.map((frame) => frame.state).filter((state) => state.startsWith('ov-'));
export const aroundStates = FRAMES.filter((frame) => frame.around).map((frame) => frame.state);

/** What is pressed once the section has settled. */
export async function arrangeOverview(page: Page, state: string) {
	const frame = FRAMES.find((item) => item.state === state);
	if (!frame?.state.startsWith('ov-')) return;
	if (!frame.days) await useGrain(page, 'Weeks');
	if (frame.by) await chooseBreakdown(page, frame.by);
	for (const key of frame.open ?? []) await openKey(page, key);
	await frame.then?.(page);
}
