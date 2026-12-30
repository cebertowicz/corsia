import { expect, type Locator, type Page, type Route } from '@playwright/test';
import { countsBody, FAILURE, listBody, section, type Seeded } from '../support/corrected-mistakes-fixture';
import { overviewBody, overviewLists, trendBody } from '../support/corrected-overview-fixture';
import { isOpen } from '../support/corrected-overview-presses';
import type { openState } from './corrected-mistakes';
import { chooseBreakdown, groupCount, openKey, overview, showPeriods, trend, useGrain } from './corrected-overview';

// What moves in the overview, one recorded step for each, with the positions read on every frame.

type Step = (name: string, state: string, run: (page: Page, seen: string[], drop: Awaited<ReturnType<typeof openState>>) => Promise<void>, reduced?: boolean) => Promise<void>;
/** One frame: the top of each table row, the right edge of each count, the control, the heights of the parts, and where the next section, the chart's heading and the table are in the window. */
type Look = { rows: number[]; counts: number[]; control: number[]; heights: number[]; trendHeight: number; below: number; places: number[] };

const GROUP = 'cause/not_followed';

/** Reads every frame while `press` runs, then until the page has had time to settle. */
async function watch(page: Page, press: () => Promise<unknown>, ms = 900): Promise<Look[]> {
	await page.evaluate(() => {
		const looks: unknown[] = [];
		const store = window as unknown as { looks: unknown[]; watching: boolean };
		store.looks = looks; store.watching = true;
		const box = document.querySelector<HTMLElement>('.measurement-scroller')!;
		const root = document.querySelector<HTMLElement>('[data-testid="measurement-corrected-mistakes"]')!;
		// Heights in the page, not on the screen, so a scroll is not read as a move.
		const y = (el: Element) => Math.round(el.getBoundingClientRect().top - box.getBoundingClientRect().top + box.scrollTop);
		const look = () => {
			const table = root.querySelector('[data-testid="corrected-overview"]');
			const rows = [...table?.querySelectorAll('tr:not(.holder)') ?? []];
			const control = table?.querySelector('.segmented');
			looks.push({
				rows: rows.map(y),
				counts: rows.flatMap((row) => [...row.querySelectorAll('button.count')].map((el) => Math.round(el.getBoundingClientRect().right))),
				control: control ? [Math.round(control.getBoundingClientRect().left), y(control)] : [],
				heights: [table, root.querySelector('[data-testid="corrected-trend"]'), root].map((el) => Math.round(el?.getBoundingClientRect().height ?? 0)),
				trendHeight: Math.round(root.querySelector('.trend-shell')?.getBoundingClientRect().height ?? 0),
				below: root.nextElementSibling ? y(root.nextElementSibling) - y(root) : 0,
				places: [root.nextElementSibling, root.querySelector('.trend h4'), table].map((el) => Math.round((el?.getBoundingClientRect().top ?? 0) * 10) / 10),
			});
			// After the frame is painted: a height that only lasts until the chart has read its width is never seen.
			if (store.watching) requestAnimationFrame(() => setTimeout(look));
		};
		look();
	});
	await press();
	await page.waitForTimeout(ms);
	return page.evaluate(() => {
		const store = window as unknown as { looks: Look[]; watching: boolean };
		store.watching = false;
		return store.looks;
	});
}

/** The different values one number took, in the order drawn. */
const path = (looks: Look[], of: (look: Look) => number) => looks.map(of).filter((value, index, all) => value !== all[index - 1]);
const spread = (values: number[]) => values.length ? Math.max(...values) - Math.min(...values) : 0;

/** What the rows did while one group grew or shrank: `held` rows are the header down to the pressed row. */
function rowsMoved(looks: Look[], held: number, seen: string[], what: string) {
	const rows = looks[0].rows.length;
	const above = Math.max(0, ...Array.from({ length: held }, (_, row) => spread(looks.map((look) => look.rows[row]))));
	const counts = Math.max(0, ...looks[0].counts.map((_, index) => spread(looks.map((look) => look.counts[index]))));
	const control = Math.max(spread(looks.map((look) => look.control[0])), spread(looks.map((look) => look.control[1])));
	let line = `${what}: ${held} rows from the header to the pressed one moved ${above} px; counts moved ${counts} px sideways; the control moved ${control} px`;
	if (rows > held) {
		const below = path(looks, (look) => look.rows[held]);
		const steps = below.slice(1).map((value, index) => value - below[index]);
		const total = below[below.length - 1] - below[0];
		const back = steps.filter((step) => Math.sign(step) !== Math.sign(total)).length;
		const together = Math.max(0, ...Array.from({ length: rows - held }, (_, index) => spread(looks.map((look) => look.rows[held + index] - look.rows[held]))));
		line += `; the ${rows - held} rows below moved ${total} px in ${steps.length} drawn steps, largest ${Math.max(0, ...steps.map(Math.abs))} px, ${back} steps backwards, spacing among them changed ${together} px`;
	}
	seen.push(line);
	return { above, counts, control };
}

/** How far each figure in a table's rows sits from the first line of its row's label. */
async function figuresOnFirstLine(page: Page, rows: Locator, what: string) {
	const offsets = await rows.evaluateAll((all) => all.flatMap((row) => {
		const middle = (cell: Element) => {
			const texts = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
			const range = document.createRange();
			while (texts.nextNode()) {
				range.selectNodeContents(texts.currentNode);
				const line = [...range.getClientRects()].find((box) => box.width > 0);
				if (line) return (line.top + line.bottom) / 2;
			}
			return null;
		};
		const label = middle(row.querySelector('th')!)!;
		return [...row.querySelectorAll('td.num')].flatMap((cell, column) => {
			const at = middle(cell);
			return at === null ? [] : [{ row: row.getAttribute('data-line'), column, offset: at - label }];
		});
	}));
	console.log(`${page.viewportSize()?.width} ${what} first-line offsets`, JSON.stringify(offsets));
	expect(offsets.length).toBeGreaterThan(0);
	for (const { row, column, offset } of offsets) expect(Math.abs(offset), `${what} ${row}, figure ${column + 1}`).toBeLessThanOrEqual(1);
}

/** Where a count answers a touch: the whole of its own row's first 44 px and nothing above it. */
async function countTarget(page: Page, count: Locator) {
	await count.scrollIntoViewIfNeeded();
	const hit = await count.evaluate((el) => {
		const cell = el.closest('td')!.getBoundingClientRect();
		const x = Math.floor(cell.right) - 1;
		const height = Number.parseFloat(getComputedStyle(el, '::after').height);
		const pixels = Array.from({ length: height + 5 }, (_, index) => Math.floor(cell.top) - 2 + index);
		const hits = pixels.filter((y) => el.contains(document.elementFromPoint(x, y)));
		return { cellTop: cell.top, height, first: hits[0], last: hits.at(-1), pixels: hits.length };
	});
	console.log(`${page.viewportSize()?.width} count target`, await count.getAttribute('data-opener'), hit);
	expect(hit.height).toBe(44);
	// Hit testing can include both rasterized edges of a fractional CSS box.
	expect(hit.pixels).toBeGreaterThanOrEqual(hit.height);
	expect(hit.pixels).toBeLessThanOrEqual(hit.height + 1);
	expect(hit.last! - hit.first! + 1).toBe(hit.pixels);
	expect(Math.abs(hit.first! - hit.cellTop)).toBeLessThanOrEqual(1);
}

export async function measureOverview(page: Page) {
	await expect(trend(page).locator('.figure strong')).toHaveCSS('font-size', '20px');
	for (const by of ['Cause', 'Resolution', 'Agent'] as const) {
		await chooseBreakdown(page, by);
		await figuresOnFirstLine(page, overview(page).locator('tr.group'), by);
	}
	await chooseBreakdown(page, 'Cause');
	const count = groupCount(page, GROUP);
	const touch = await page.evaluate(() => matchMedia('(pointer: coarse)').matches);
	if (touch) await countTarget(page, count);
	await showPeriods(page);
	await expect(trend(page).locator('.table-wrap')).toBeVisible();
	await page.waitForTimeout(600);
	await figuresOnFirstLine(page, trend(page).locator('tr[data-line]'), 'Weeks');
	// The first week also says it has few outcomes, so on a phone its label takes two lines.
	if (touch) for (const row of [0, 1]) await countTarget(page, trend(page).locator('tr[data-line] button.count').nth(row));
	await trend(page).locator('[data-periods]').click();
	await expect(trend(page).locator('.table-wrap')).toHaveCount(0);
	if (!await page.evaluate(() => matchMedia('(hover: hover)').matches)) return;
	const background = () => count.evaluate((el) => getComputedStyle(el).backgroundColor);
	const settledBackground = () => count.evaluate(async (el) => {
		await new Promise<void>((done) => requestAnimationFrame(() => done()));
		await Promise.all(el.getAnimations().map((animation) => animation.finished.catch(() => undefined)));
		return getComputedStyle(el).backgroundColor;
	});
	await page.mouse.move(0, 0);
	const rest = await settledBackground();
	await count.hover();
	const hover = await settledBackground();
	await page.mouse.down();
	const press = await background();
	await page.mouse.move(0, 0);
	await page.mouse.up();
	const released = await settledBackground();
	console.log(`${page.viewportSize()?.width} count backgrounds`, { rest, hover, press, released });
	expect(new Set([rest, hover, press]).size).toBe(3);
	expect(released).toBe(rest);
	await expect(count).toHaveAttribute('aria-expanded', 'false');
}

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

export async function overviewMotion(step: Step, seeded: Seeded) {
	for (const [id, how, reduced] of [['19a', 'A group opens and closes', false], ['19g', 'A group opens and closes with reduced motion', true]] as const) {
		await step(`${id}. ${how}, and no row above it moves`, 'ov-ideal', async (page, seen) => {
			const count = groupCount(page, GROUP);
			const held = await count.evaluate((el) => {
				const rows = [...el.closest('[data-testid="corrected-overview"]')!.querySelectorAll('tr:not(.holder)')];
				return rows.indexOf(el.closest('tr')!) + 1;
			});
			for (const open of [true, false]) {
				const looks = await watch(page, async () => { await count.click(); await isOpen(count, open); });
				const moved = rowsMoved(looks, held, seen, open ? 'opening' : 'closing');
				expect(moved.above, 'a row above the pressed one moved').toBeLessThanOrEqual(1);
				expect(moved.control, 'the control moved').toBeLessThanOrEqual(1);
				await page.waitForTimeout(500);
			}
		}, reduced);
	}
	await step('19b. The breakdown switches', 'ov-ideal', async (page, seen) => {
		for (const by of ['Resolution', 'Agent', 'Cause'] as const) {
			const looks = await watch(page, () => chooseBreakdown(page, by));
			const control = Math.max(spread(looks.map((look) => look.control[0])), spread(looks.map((look) => look.control[1])));
			seen.push(`to ${by}: the control moved ${control} px; table heights drawn: ${path(looks, (look) => look.heights[0]).join(', ')}`);
			expect(control, 'the control moved').toBeLessThanOrEqual(1);
			await page.waitForTimeout(500);
		}
	});
	await step('19c. The table by period opens and closes', 'ov-ideal', async (page, seen) => {
		for (const press of [() => showPeriods(page), () => trend(page).getByRole('button', { name: /^Hide corrections by/ }).click()]) {
			const looks = await watch(page, press);
			seen.push(`trend heights drawn: ${path(looks, (look) => look.heights[1]).join(', ')}`);
			await page.waitForTimeout(500);
		}
	});
	await step('19d. Days and Weeks change', 'ov-ideal', async (page, seen) => {
		for (const grain of ['Days', 'Weeks'] as const) {
			const looks = await watch(page, async () => { await useGrain(page, grain); await expect(trend(page).locator('h4')).toContainText(grain === 'Days' ? 'by day' : 'by week'); }, 1_200);
			seen.push(`to ${grain}: trend heights drawn: ${path(looks, (look) => look.heights[1]).join(', ')}`);
			await page.waitForTimeout(500);
		}
	});
	await step('19e. The chart arrives after the counts', 'ov-ideal', async (page, seen) => {
		for (const grain of ['Weeks', 'Days'] as const) {
			const by = grain === 'Days' ? 'by day' : 'by week';
			await useGrain(page, grain);
			await expect(trend(page).locator('h4')).toContainText(by);
			let release = () => {};
			const held = new Promise<void>((done) => { release = done; });
			const hold = async (route: Route) => { await held; await route.fallback(); };
			await page.route('**/corrected-mistakes/trend**', hold);
			await page.reload();
			await expect(overview(page)).toBeVisible({ timeout: 30_000 });
			await overview(page).evaluate((el) => el.scrollIntoView({ block: 'center' }));
			await page.waitForTimeout(1_000);
			const space = Math.round((await trend(page).boundingBox())!.height);
			const looks = await watch(page, async () => { release(); await expect(trend(page).locator('h4')).toContainText(by); await expect(trend(page).locator('svg[role="img"]:visible')).toBeVisible(); }, 1_500);
			seen.push(`${grain}: held ${space}px; trend heights drawn as it arrives: ${path(looks, (look) => look.heights[1]).join(', ')}; table heights: ${path(looks, (look) => look.heights[0]).join(', ')}`);
			await page.unroute('**/corrected-mistakes/trend**', hold);
		}
	});
	await step('19h. How tall the parts are, for the pack’s estimate of 450px and 350px at 1440', 'ov-ideal', async (page, seen) => {
		const tall = async (id: string) => Math.round((await page.getByTestId(id).boundingBox())!.height);
		seen.push(`table and notes ${await tall('corrected-overview')}px; trend ${await tall('corrected-trend')}px; the whole section ${await tall('measurement-corrected-mistakes')}px`);
		// How tall a press on each control is: the points above and below its middle that still reach it.
		const reach = (selector: string) => overview(page).locator(selector).evaluateAll((buttons) => buttons.map((button) => {
			button.scrollIntoView({ block: 'center' });
			const box = button.getBoundingClientRect();
			const x = box.left + box.width / 2, middle = Math.round(box.top + box.height / 2);
			let tall = 0;
			for (let y = middle - 30; y <= middle + 30; y++) if (button.contains(document.elementFromPoint(x, y))) tall++;
			return { name: button.textContent!.trim(), top: Math.round(box.top + window.scrollY), drawn: Math.round(box.height), reaches: tall, right: Math.round(box.right), width: Math.round(box.width) };
		}));
		const options = await reach('.segmented button');
		seen.push(`options: ${options.map((o) => `"${o.name}" drawn ${o.width}x${o.drawn}px, reached over ${o.reaches}px`).join('; ')}`);
		const lines = await overview(page).locator('.segmented button').evaluateAll((buttons) => new Set(buttons.map((button) => Math.round(button.getBoundingClientRect().top))).size);
		seen.push(`the options are on ${lines} line`);
		const numbers = await reach('tbody button.count');
		seen.push(`counts: reached over ${[...new Set(numbers.map((o) => o.reaches))].join(', ')}px; right edges at ${[...new Set(numbers.map((o) => o.right))].join(', ')}px`);
	});
	await step('19f. A chat that was deleted: its row leaves an open group with its count', 'ov-ideal', async (page, seen) => {
		const [response] = await Promise.all([page.waitForResponse((reply) => reply.url().includes('/corrected-mistakes/list')), openKey(page, GROUP)]);
		const body = await response.json() as { items: { subject_key: string; point: number | null }[] };
		const gone = body.items[1];
		// Every row of the group, served in pages as the server does: a fake that ignores the offset is read for ever.
		const all = listBody('ov-ideal', seeded, new URL('http://fixture/list?breakdown=cause&group=not_followed&offset=0&limit=100')).items;
		const same = (item: { subject_key: string; point: number | null }) => item.subject_key === gone.subject_key && item.point === gone.point;
		const lists = overviewLists('ov-ideal')!;
		const rest = { ...lists, sorted: lists.sorted.filter((item) => !same(item)) };
		expect(rest.sorted.length, 'the pressed row is not in the sample').toBe(lists.sorted.length - 1);
		const before = await groupCount(page, GROUP).textContent();
		const rows = await section(page).locator(`[data-list="${GROUP}"] li.point`).count();
		await page.route('**/api/delegation/threads/*/status*', (route) => route.fulfill({ status: 404, json: { detail: 'gone' } }));
		// From the press on, the server lists neither it nor its count.
		await page.route('**/corrected-mistakes/overview**', (route) => route.fulfill({ json: overviewBody(countsBody('ov-ideal', rest), rest, 'ov-ideal', new URL(route.request().url()).searchParams.get('grain')) }));
		await page.route('**/corrected-mistakes/list**', (route) => {
			const url = new URL(route.request().url());
			const left = all.filter((item) => !same(item));
			const offset = Number(url.searchParams.get('offset')), end = offset + Number(url.searchParams.get('limit'));
			return route.fulfill({ json: { items: left.slice(offset, end), next_offset: end < left.length ? end : null } });
		});
		const looks = await watch(page, async () => {
			await section(page).locator(`[data-list="${GROUP}"] li.point .made button.link`).nth(1).click();
			await expect(page.locator('.toast')).toContainText('That chat was deleted', { timeout: 20_000 });
		}, 1_500);
		await expect(groupCount(page, GROUP)).toHaveText(String(Number(before) - 1));
		await expect(groupCount(page, GROUP)).toBeFocused();
		seen.push(`the count went from ${before} to ${await groupCount(page, GROUP).textContent()}; rows shown ${rows} then ${await section(page).locator(`[data-list="${GROUP}"] li.point`).count()}; focus on the count; table heights drawn: ${path(looks, (look) => look.heights[0]).join(', ')}`);
	});
}
