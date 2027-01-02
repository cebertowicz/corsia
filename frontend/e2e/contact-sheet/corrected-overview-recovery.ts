import { expect, type Locator, type Page, type Route } from '@playwright/test';
import { FAILURE, section } from '../support/corrected-mistakes-fixture';
import { overviewLists, trendBody } from '../support/corrected-overview-fixture';
import { overview, trend, useGrain } from './corrected-overview';
import { path, spread, watch, type Look } from './corrected-overview-look';

// What moves when a read of the overview fails, and when a later one gets through.

const TREND = '**/corrected-mistakes/trend**';
const OVERVIEW = '**/corrected-mistakes/overview**';
type Where = 'beside' | 'between' | 'above' | 'below';
/** Puts the section under the chart in the window, that and the end of the table over it, or the chart just out of the window above or below. */
const place = (page: Page, where: Where) => page.evaluate((where) => {
	const box = document.querySelector<HTMLElement>('.measurement-scroller')!, view = box.getBoundingClientRect();
	const root = document.querySelector<HTMLElement>('[data-testid="measurement-corrected-mistakes"]')!;
	const part = root.querySelector('.trend-shell')!.getBoundingClientRect();
	const next = root.nextElementSibling!.getBoundingClientRect();
	box.scrollTop += where === 'beside' ? next.top - view.top - view.height * 0.6 : where === 'between' ? next.top - view.bottom + 40 : where === 'above' ? part.bottom - view.top + 4 : part.top - view.bottom - 4;
}, where);
/** How far the next section, the chart's heading and the table moved in the window, at most. */
const moved = (looks: Look[]) => looks[0].places.map((_, index) => Math.round(spread(looks.map((look) => look.places[index])) * 10) / 10);

/**
 * A chart whose first read fails: what moves when it fails, when a later try gets through, and on the press that draws it.
 * Without `anchored` the browser's own scroll anchoring is off, as in a browser that has none, so only the page's code holds the place.
 */
export async function measureRecovery(page: Page, reduced: boolean, anchored: boolean) {
	const width = page.viewportSize()?.width, motion = `${reduced ? 'reduced' : 'normal'} ${anchored ? 'anchored' : 'unanchored'}`;
	const failed = trend(page).getByText('Couldn’t load the chart.').first();
	const offered = trend(page).getByRole('button', { name: 'Show the chart' });
	const drawn = trend(page).locator('svg[role="img"]:visible');
	const answer = (route: Route) => route.fulfill({ json: trendBody('ov-ideal', overviewLists('ov-ideal')!, 'weeks') });
	const fail = (route: Route) => route.fulfill({ status: 500, json: FAILURE });
	const visit = async (first: (route: Route) => unknown) => {
		await page.unroute(TREND);
		await page.route(TREND, first);
		await page.reload();
		if (!anchored) await page.addStyleTag({ content: '.measurement-scroller, .measurement-scroller * { overflow-anchor: none !important }' });
		await expect(overview(page)).toBeVisible({ timeout: 30_000 });
		await useGrain(page, 'Weeks');
		await page.waitForTimeout(1_000);
	};
	const recovers = async () => { await page.unroute(TREND); await page.route(TREND, answer); };
	/** Presses the offer by keyboard with every read failing again: the chart already read is drawn, and the keyboard goes on from it. `titleAbove`: the button in the window and the chart's heading over it. */
	const pressesOffer = async (titleAbove = false) => {
		await page.unroute(TREND);
		await page.route(TREND, fail);
		await offered.focus();
		if (titleAbove) await offered.evaluate((el) => { const box = el.closest('.measurement-scroller')!; box.scrollTop += el.getBoundingClientRect().top - box.getBoundingClientRect().top - 2; });
		const looks = await watch(page, async () => { await page.keyboard.press('Enter'); await expect(drawn).toBeVisible(); });
		const title = trend(page).locator('h4');
		await expect(title).toBeFocused();
		await expect(title).toBeInViewport({ ratio: 1 });
		await page.keyboard.press('Tab');
		await expect(trend(page).locator('button[data-periods]')).toBeFocused();
		return looks;
	};

	for (const where of ['above', 'below'] as const) {
		await visit(fail);
		await expect(failed).toBeAttached();
		await place(page, where);
		const looks = await watch(page, async () => { await recovers(); await expect(drawn).toBeAttached({ timeout: 40_000 }); }, 1_500);
		const by = moved(looks);
		console.log(`${width} ${motion} chart drawn unseen, ${where} the window: next section, chart heading and table moved`, by, 'heights', path(looks, (look) => look.trendHeight));
		if (where === 'above') expect(by[0], 'the section being read moved').toBeLessThanOrEqual(1);
		else expect(by[2], 'the table being read moved').toBeLessThanOrEqual(1);
		await expect(offered).toHaveCount(0);
	}

	await visit(fail);
	await place(page, 'beside');
	const waits = await watch(page, async () => { await recovers(); await expect(offered).toBeVisible({ timeout: 40_000 }); }, 1_500);
	console.log(`${width} ${motion} chart offered in the window: moved`, moved(waits), 'heights', path(waits, (look) => look.trendHeight));
	expect(Math.max(...moved(waits)), 'something moved with nothing pressed').toBeLessThanOrEqual(1);
	await expect(drawn).toHaveCount(0);
	const looks = await pressesOffer();
	const heights = path(looks, (look) => look.trendHeight);
	const below = path(looks, (look) => look.below);
	console.log(`${width} ${motion} chart drawn on the press`, { heights, below });
	for (const values of [heights, below]) {
		const steps = values.slice(1).map((value, index) => value - values[index]);
		expect(steps.every((step) => step > 0)).toBe(true);
		if (reduced) expect(steps).toHaveLength(1);
		else {
			expect(steps.length).toBeGreaterThan(2);
			expect(Math.max(...steps)).toBeLessThan((values.at(-1)! - values[0]) / 2);
		}
	}

	// The first failure: in the window it keeps the space held while the read was out, and out of it takes its own height.
	const failsFirst = async (where: Where) => {
		let release = () => {};
		const held = new Promise<void>((done) => { release = done; });
		await visit(async (route) => { await held; await fail(route); });
		await place(page, where);
		const drops = await watch(page, async () => { release(); await expect(failed).toBeAttached({ timeout: 30_000 }); });
		console.log(`${width} ${motion} first failure, chart ${where}: moved`, moved(drops), 'next section', path(drops, (look) => look.places[0]), 'heights', path(drops, (look) => look.trendHeight));
		if (where === 'above') expect(moved(drops)[0], 'the section being read moved').toBeLessThanOrEqual(1);
		else expect(Math.max(...moved(drops)), 'a failure in the window moved something').toBeLessThanOrEqual(1);
	};
	await failsFirst('above');
	await failsFirst('beside');
	await failsFirst('between');
	const inPlace = await watch(page, async () => { await recovers(); await expect(offered).toBeVisible({ timeout: 40_000 }); }, 1_500);
	console.log(`${width} ${motion} offered in the kept space: moved`, moved(inPlace), 'heights', path(inPlace, (look) => look.trendHeight));
	expect(Math.max(...moved(inPlace)), 'something moved with nothing pressed').toBeLessThanOrEqual(1);
	// With the browser's anchoring off, pressed with the heading out of the window, which then has to come back into it.
	const fills = await pressesOffer(!anchored);
	console.log(`${width} ${motion} chart drawn on the press in the kept space${anchored ? '' : ', heading above the window'}: moved`, moved(fills), 'heights', path(fills, (look) => look.trendHeight));
	await failsFirst('between');
	await place(page, 'above');
	const unseen = await watch(page, async () => { await recovers(); await expect(drawn).toBeAttached({ timeout: 40_000 }); }, 1_500);
	console.log(`${width} ${motion} kept space scrolled out of the window, then drawn: moved`, moved(unseen), 'heights', path(unseen, (look) => look.trendHeight));
	expect(moved(unseen)[0], 'the section being read moved').toBeLessThanOrEqual(1);

	// "Trying again" gives way to Retry in the same room, with the reference the server sent and with none.
	for (const body of [FAILURE, {}]) {
		let release = () => {};
		const held = new Promise<void>((done) => { release = done; });
		await visit(async (route) => { await held; await route.fulfill({ status: 500, json: body }); });
		await place(page, 'beside');
		const said = await watch(page, async () => {
			release();
			await expect(trend(page).getByText('Trying again.')).toBeVisible({ timeout: 30_000 });
			await expect(trend(page).locator('.trying > .reference .shown').last()).toHaveText('reference' in body ? `Reference: ${FAILURE.reference}` : '');
			await expect(trend(page).getByRole('button', { name: 'Retry' })).toBeVisible({ timeout: 40_000 });
		});
		console.log(`${width} ${motion} "Trying again" to Retry, ${'reference' in body ? 'with a reference' : 'with none'}: moved`, moved(said), 'heights', path(said, (look) => look.trendHeight));
		expect(Math.max(...moved(said)), 'the reference line moved something').toBeLessThanOrEqual(1);
	}

	// A slow Retry. Someone who stays gets the chart; someone who has gone on to the next section keeps their place and their selection.
	const slowRetry = async (retry: Locator, address: string, leaves: Where | null, arrives: Locator, press = () => retry.click(), then = async () => {}) => {
		let release = () => {};
		const held = new Promise<void>((done) => { release = done; });
		await page.unroute(address);
		await page.route(address, async (route) => { await held; await (address === TREND ? answer(route) : route.fallback()); });
		const asked = page.waitForRequest(address);
		await press();
		await asked;
		await then();
		if (leaves) {
			if (address === TREND) await place(page, leaves);
			await section(page).evaluate((el, scrolls) => {
				const title = el.nextElementSibling!.querySelector('h2, h3')!;
				if (scrolls) title.scrollIntoView({ block: 'center', behavior: 'instant' });
				getSelection()!.selectAllChildren(title);
			}, address !== TREND);
		}
		const picked = () => page.evaluate(() => String(getSelection()));
		const before = await picked();
		const looks = await watch(page, async () => { release(); await expect(arrives).toBeVisible(); }, 1_200);
		if (leaves) {
			expect(before).not.toBe('');
			expect(await picked()).toBe(before);
			expect(moved(looks)[0], 'the section being read moved').toBeLessThanOrEqual(1);
		}
		return looks;
	};
	const chartRetry = trend(page).getByRole('button', { name: 'Retry', exact: true });
	for (const leaves of [null, 'beside', 'above'] as const) {
		await visit(fail);
		await expect(chartRetry).toBeVisible({ timeout: 30_000 });
		const looks = await slowRetry(chartRetry, TREND, leaves, leaves === 'beside' ? offered : drawn);
		console.log(`${width} ${motion} slow Retry, person ${leaves ? `gone on, chart ${leaves}` : 'still there'}: moved`, moved(looks));
		if (!leaves) await expect(trend(page).locator('h4')).toBeFocused();
		if (leaves !== 'beside') continue;
		await expect(drawn).toHaveCount(0);
		// The focus was still on Retry, so the next Enter presses what took its place.
		await expect(offered).toBeFocused();
		await pressesOffer();
	}
	const countsRetry = section(page).getByRole('button', { name: 'Retry', exact: true });
	const failsCounts = async () => {
		await page.unroute(TREND);
		await page.unroute(OVERVIEW);
		await page.route(OVERVIEW, fail);
		await page.reload();
		if (!anchored) await page.addStyleTag({ content: '.measurement-scroller, .measurement-scroller * { overflow-anchor: none !important }' });
		await expect(countsRetry).toBeVisible({ timeout: 30_000 });
	};
	const counts = section(page).getByRole('button', { name: 'Show your corrections' });
	// Waiting is staying, however Retry was pressed. A click further down that selects nothing, and moves neither the page nor the focus to a control, is not.
	if (anchored && !reduced) for (const [address, retry, ready, arrives] of [[TREND, chartRetry, offered, drawn], [OVERVIEW, countsRetry, counts, overview(page)]] as const) {
		const fails = async () => { await (address === TREND ? visit(fail) : failsCounts()); await expect(retry).toBeVisible({ timeout: 30_000 }); };
		const key = (name: string, times: number) => async () => { await retry.focus(); for (let i = 0; i < times; i++) await page.keyboard.down(name); await page.keyboard.up(name); };
		const ways = { [width! < 768 ? 'tap' : 'click']: () => width! < 768 ? retry.tap() : retry.click(), 'Enter held down': key('Enter', 4), Space: key('Space', 1) };
		for (const [way, press] of Object.entries(ways)) {
			await fails();
			await slowRetry(retry, address, null, arrives, press);
			console.log(`${width} ${address === TREND ? 'chart' : 'counts'} Retry pressed by ${way}, person still there: drawn`);
			await expect(ready).toHaveCount(0);
		}
		await fails();
		const title = section(page).locator('xpath=following-sibling::*[1]').getByRole('heading').first();
		await title.evaluate((el) => el.scrollIntoView({ block: 'center', behavior: 'instant' }));
		await retry.evaluate((el: HTMLElement) => el.focus({ preventScroll: true }));
		const clicked = await slowRetry(retry, address, null, ready, () => page.keyboard.press('Enter'), () => width! < 768 ? title.tap() : title.click());
		console.log(`${width} ${address === TREND ? 'chart' : 'counts'} plain ${width! < 768 ? 'tap' : 'click'} on the next section while Retry is out: moved`, moved(clicked));
		expect(await page.evaluate(() => String(getSelection()))).toBe('');
		expect(moved(clicked)[0], 'the section being read moved').toBeLessThanOrEqual(1);
		await expect(arrives).toHaveCount(0);
	}
	await failsCounts();
	const late = await slowRetry(countsRetry, OVERVIEW, 'beside', counts);
	console.log(`${width} ${motion} slow Retry of the counts, person gone on: moved`, moved(late));
	await expect(counts).toBeFocused();
	await page.unroute(OVERVIEW);
	await page.route(OVERVIEW, fail);
	await counts.click();
	await expect(overview(page)).toBeVisible();
	await expect(section(page).locator('#corrected-title')).toBeFocused();
	await page.unroute(OVERVIEW);
}
