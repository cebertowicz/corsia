import path from 'node:path';
import { expect, type Page, type Route } from '@playwright/test';
import { AGENT, FAILURE, madeLink, openSidebarLink, section } from '../support/corrected-mistakes-fixture';
import type { Overview } from '../../src/lib/components/correctedOverview';
import type { Trend } from '../../src/lib/components/correctedTrend';
import { openKey, overview, showPeriods, trend, useGrain } from './corrected-overview';
import { spread, watch, type Look } from './corrected-overview-look';

// What someone reading one part sees when the other part's read fails, or when an answer comes after they have gone on.

const TREND = '**/corrected-mistakes/trend**';
const OVERVIEW = '**/corrected-mistakes/overview**';
const GROUP = 'cause/not_followed';
type Answers = { overview: Overview; trend: Trend };

const fail = (route: Route) => route.fulfill({ status: 500, json: FAILURE });
/** How far the chart's heading and the table moved in the window, at most. */
const moved = (looks: Look[]) => [1, 2].map((index) => Math.round(spread(looks.map((look) => look.places[index])) * 10) / 10);
export const drawn = (page: Page) => trend(page).locator('svg[role="img"]:visible');
export const retry = (page: Page, line: '.old' | '.none') => section(page).locator(`${line} .read-failed`).getByRole('button', { name: 'Retry', exact: true });
export const updates = (page: Page) => section(page).getByRole('button', { name: 'Show updates' });
export const title = (page: Page) => section(page).locator('#corrected-title');

/** Holds both reads until the returned function answers them; a part with no answer fails. */
async function hold(page: Page, answers: Partial<Answers>, parts: (keyof Answers)[] = ['overview', 'trend']) {
	const { promise, resolve } = Promise.withResolvers<void>();
	for (const part of parts) {
		const address = part === 'trend' ? TREND : OVERVIEW;
		await page.unroute(address);
		await page.route(address, async (route) => { await promise; await (answers[part] ? route.fulfill({ json: answers[part] }) : fail(route)); });
	}
	return resolve;
}
export async function free(page: Page) { await page.unroute(TREND); await page.unroute(OVERVIEW); }
export async function visit(page: Page) {
	await page.reload();
	await expect(section(page)).toBeVisible({ timeout: 30_000 });
}
/** Reads the same selection again with both reads failing: what is drawn stays, and one line says it is old. */
export async function failsRefresh(page: Page) {
	await free(page);
	await page.route(TREND, fail); await page.route(OVERVIEW, fail);
	await useGrain(page, 'Weeks'); await page.waitForTimeout(300);
	await useGrain(page, 'Days');
	await expect(section(page).locator('.old')).toContainText('Couldn’t refresh.', { timeout: 30_000 });
	await page.waitForTimeout(300);
}
/** Scrolls to what is read, and selects it: from then on the person is there. */
const reads = (page: Page, selector: string) => section(page).evaluate((el, selector) => {
	const what = el.querySelector(selector)!;
	what.scrollIntoView({ block: 'center', behavior: 'instant' });
	getSelection()!.selectAllChildren(what);
}, selector);
export const picked = (page: Page) => page.evaluate(() => String(getSelection()));

export async function measureLate(page: Page, out: string) {
	const width = page.viewportSize()!.width;
	const say = (what: string, ...more: unknown[]) => console.log(`${width} late: ${what}`, ...more);
	const answersOf = async (): Promise<Answers> => {
		await free(page);
		const got = Promise.all([page.waitForResponse(OVERVIEW), page.waitForResponse(TREND)]);
		await visit(page);
		const [counts, periods] = await got;
		return { overview: await counts.json(), trend: await periods.json() };
	};
	// The address keeps it from here on.
	await useGrain(page, 'Days');
	const now = await answersOf();
	/** One count fewer, so the parts below take another place when this is drawn, and other figures in both. */
	const next: Answers = {
		overview: { ...now.overview, waiting: now.overview.waiting + 40, set_aside: 0 },
		trend: { ...now.trend, periods: now.trend.periods.map((period) => ({ ...period, corrections: period.corrections + 3 })) },
	};

	// The chart is being read when the counts' first read fails.
	let answer = await hold(page, {}, ['overview']);
	await visit(page);
	await expect(drawn(page)).toBeVisible({ timeout: 30_000 });
	await showPeriods(page);
	const period = await trend(page).locator('button.count[data-opener^="day/"]').last().getAttribute('data-opener') as string;
	await openKey(page, period);
	await page.waitForTimeout(500);
	await reads(page, '.trend h4');
	let looks = await watch(page, async () => { answer(); await expect(retry(page, '.none')).toBeAttached({ timeout: 20_000 }); }, 1_500);
	say('counts fail while the chart is read: chart heading moved', moved(looks)[0]);
	expect(moved(looks)[0], 'the chart being read moved').toBeLessThanOrEqual(1);
	await expect(drawn(page)).toBeVisible();
	await expect(section(page).locator(`[data-list="${period}"] li.point`).first()).toBeVisible();

	// Then the chart's own refresh fails too: two lines, and one press reads both.
	const stood = () => section(page).evaluate((el) => el.querySelector('.trend h4')!.getBoundingClientRect().top - el.getBoundingClientRect().top);
	const at = await stood();
	await failsRefresh(page);
	await expect(retry(page, '.none')).toBeVisible();
	say('two lines: the chart stands lower by', await stood() - at);
	expect(Math.abs(await stood() - at), 'the second line moved the chart').toBeLessThanOrEqual(1);
	await title(page).evaluate((el) => el.scrollIntoView({ block: 'start', behavior: 'instant' }));
	await page.waitForTimeout(400);
	await page.screenshot({ path: path.join(out, `late-both-lines-${width}.png`) });
	const lines = await section(page).evaluate((el) => [...el.querySelectorAll('#corrected-title, .old .read-failed, .none .read-failed')].map((line) => {
		const { left, right, top, bottom } = line.getBoundingClientRect();
		return { left, right, top, bottom };
	}));
	for (const [index, a] of lines.entries()) for (const b of lines.slice(index + 1)) {
		const over = Math.min(a.right, b.right) - Math.max(a.left, b.left) > 1 && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 1;
		// The heading's box is as wide as its row at some widths; its words are what a line must not cover.
		if (index) expect(over, 'the two lines cover each other').toBe(false);
		else if (over) say('a line shares the heading’s row', a, b);
	}
	const bodies = { overview: 0, trend: 0 };
	const count = (request: { url: () => string }) => { if (request.url().includes('/corrected-mistakes/overview')) bodies.overview++; if (request.url().includes('/corrected-mistakes/trend')) bodies.trend++; };
	answer = await hold(page, next);
	page.on('request', count);
	await retry(page, '.none').click();
	await page.waitForTimeout(300);
	answer();
	await expect(section(page).locator('.read-failed')).toHaveCount(0, { timeout: 20_000 });
	await expect(overview(page)).toBeVisible();
	await expect(title(page)).toBeFocused();
	page.off('request', count);
	say('one press on two lines read', bodies);
	expect(bodies).toEqual({ overview: 1, trend: 1 });

	// The other way round: the counts have failed when the chart arrives.
	answer = await hold(page, { trend: now.trend }, ['trend']);
	await page.unroute(OVERVIEW); await page.route(OVERVIEW, fail);
	await visit(page);
	await expect(retry(page, '.none')).toBeVisible({ timeout: 20_000 });
	looks = await watch(page, async () => { answer(); await expect(drawn(page)).toBeVisible(); }, 1_200);
	say('chart arrives after the counts failed: chart heading moved', moved(looks)[0], 'heights', [...new Set(looks.map((look) => look.trendHeight))]);
	expect(moved(looks)[0], 'the chart’s heading moved').toBeLessThanOrEqual(1);

	// An answer that comes after the person has gone on from Retry, to an open list and to the chart.
	for (const [what, selector] of [['an open list', `[data-list="${GROUP}"] li.point`], ['the counts', '.line'], ['the chart', '.trend h4']] as const) {
		for (const same of [false, true]) {
			await answersOf();
			await expect(drawn(page)).toBeVisible({ timeout: 30_000 });
			await openKey(page, GROUP);
			await failsRefresh(page);
			answer = await hold(page, same ? now : next);
			await retry(page, '.old').click();
			await reads(page, selector);
			const before = await picked(page);
			expect(before).not.toBe('');
			looks = await watch(page, async () => { answer(); await (same ? expect(section(page).locator('.old .read-failed')).toHaveCount(0, { timeout: 20_000 }) : expect(updates(page)).toBeAttached({ timeout: 20_000 })); }, 1_500);
			say(`reading ${what}, ${same ? 'the same answer: line gone' : 'another answer: offered'}. Chart heading and table moved`, moved(looks));
			expect(Math.max(...moved(looks)), `${what} being read moved`).toBeLessThanOrEqual(1);
			expect(await picked(page)).toBe(before);
			if (same) continue;
			await updates(page).click();
			await expect(section(page).locator('.line').first()).toContainText(String(next.overview.waiting));
			await expect(section(page).locator('.old .read-failed')).toHaveCount(0);
			await expect(title(page)).toBeFocused();
		}
	}

	// Someone who stays gets both, whichever is read first, though the first one drawn moves the page under them.
	for (const first of ['overview', 'trend'] as const) {
		await answersOf();
		await expect(drawn(page)).toBeVisible({ timeout: 30_000 });
		await failsRefresh(page);
		const quick = await hold(page, next, [first]);
		const slow = await hold(page, next, [first === 'overview' ? 'trend' : 'overview']);
		await retry(page, '.old').click();
		quick(); await page.waitForTimeout(700); slow();
		await expect(section(page).locator('.old .read-failed')).toHaveCount(0, { timeout: 20_000 });
		await expect(section(page).locator('.line').first()).toContainText(String(next.overview.waiting));
		await expect(title(page)).toBeFocused();
		say(`stayed, ${first} first: both drawn, focus on the heading`);
	}

	// A row opened from the project's chart after another agent was chosen comes back to the project.
	await answersOf();
	await expect(drawn(page)).toBeVisible({ timeout: 30_000 });
	await showPeriods(page);
	await openKey(page, period);
	const showing = page.getByRole('button', { name: /Showing:/ });
	const chosen = await showing.textContent();
	answer = await hold(page, now);
	await showing.click();
	await page.getByRole('combobox', { name: 'Search projects and agents' }).fill(AGENT);
	await page.getByRole('option', { name: new RegExp(`^${AGENT}`) }).first().click();
	await expect(showing).not.toHaveText(chosen!);
	const row = section(page).locator(`[data-list="${period}"] li.point`).first();
	const pressed = await madeLink(row).getAttribute('data-opener');
	await madeLink(row).click();
	await expect(page.locator('.measurement-scroller')).toHaveCount(0, { timeout: 20_000 });
	answer();
	await free(page);
	await openSidebarLink(page);
	const opener = section(page).locator(`button[data-opener="${pressed}"]`);
	await expect(opener).toBeFocused({ timeout: 20_000 });
	await page.waitForTimeout(1_500);
	await expect(showing).toHaveText(chosen!);
	await expect(opener).toBeFocused();
	say('back from a row of the project’s chart: the project is chosen, its row has the focus');

	// The same for the unit, after a switch that failed.
	await page.route(TREND, fail);
	await useGrain(page, 'Weeks');
	await expect(section(page).locator('.old')).toContainText('Couldn’t refresh.', { timeout: 30_000 });
	await opener.click();
	await expect(page.locator('.measurement-scroller')).toHaveCount(0, { timeout: 20_000 });
	await free(page);
	await openSidebarLink(page);
	await expect(opener).toBeFocused({ timeout: 20_000 });
	await expect(page.getByRole('group', { name: 'Grain' }).getByRole('button', { name: 'Days', exact: true })).toHaveAttribute('aria-pressed', 'true');
	say('back from a day’s row after a failed switch to Weeks: Days is chosen, the row has the focus');
}
