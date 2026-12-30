import { expect, type Locator, type Page, type Route } from '@playwright/test';
import { countsBody, listBody, section, type Seeded } from '../support/corrected-mistakes-fixture';
import { overviewBody, overviewLists } from '../support/corrected-overview-fixture';
import { isOpen } from '../support/corrected-overview-presses';
import { chooseBreakdown, groupCount, openKey, overview, showPeriods, trend, useGrain } from './corrected-overview';
import { path, spread, watch, type Look, type Step } from './corrected-overview-look';

// What moves in the overview, one recorded step for each, with the positions read on every frame.

const GROUP = 'cause/not_followed';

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
