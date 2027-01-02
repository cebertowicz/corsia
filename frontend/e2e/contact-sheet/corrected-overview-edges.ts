import { expect, type Page } from '@playwright/test';
import { AGENT, countsBody, listBody, openSidebarLink, PROJECT, section, WRITER, type Seeded } from '../support/corrected-mistakes-fixture';
import { sampleAgentId } from '../support/corrected-overview-sample';
import { overviewBody, overviewLists } from '../support/corrected-overview-fixture';
import { chooseAgent, everyCount, isOpen, press } from '../support/corrected-overview-presses';
import { selectProjectScope } from '../support/measurement-fixture';
import { chooseBreakdown, groupCount, openKey, overview, showPeriods, trend, useGrain } from './corrected-overview';
import type { Step } from './corrected-overview-look';
import { BREAKDOWNS, counts, openGroups } from './corrected-overview-walk';

// The overview's rarer states and longer presses, after the walk in corrected-overview-walk.ts.

/** The reads answer as if every point under "didn't follow it" had gone since the page was left. */
async function loseGroup(page: Page) {
	const lists = overviewLists('ov-ideal')!;
	const rest = { ...lists, sorted: lists.sorted.filter((item) => item.cause !== 'not_followed') };
	await page.route('**/corrected-mistakes/overview**', (route) => route.fulfill({ json: overviewBody(countsBody('ov-ideal', rest), rest, 'ov-ideal', new URL(route.request().url()).searchParams.get('grain')) }));
}

export async function overviewEdges(step: Step, narrow: boolean, shot: (page: Page, name: string) => Promise<unknown>, seeded: Seeded) {
	const pointer = narrow ? 'tap' : 'click';
	await step('16. The three parts, with everything in Local only work, in every breakdown', 'ov-local', async (page, seen) => {
		for (const by of BREAKDOWNS) {
			await chooseBreakdown(page, by);
			await everyCount(page, counts(page), seen, narrow);
		}
		await shot(page, 'local');
	});
	await step('16b. A public point naming a private task and file, in every breakdown', 'ov-long', async (page, seen) => {
		for (const [by, key] of [['Cause', 'cause/not_followed'], ['Resolution', 'ended/instruction'], ['Agent', `agent/${sampleAgentId(WRITER)}`]] as const) {
			await chooseBreakdown(page, by);
			// The state arrives with the first of these already open.
			if (await groupCount(page, key).getAttribute('aria-expanded') !== 'true') await openKey(page, key);
			const row = overview(page).locator(`[data-list="${key}"] li.point`).filter({ hasText: 'I used the same opening line for every client.' });
			for (const said of ['1 task in Local only work', 'a file in Local only work']) {
				await expect(row.getByText(said)).toBeVisible();
				await expect(row.getByRole('button', { name: said })).toHaveCount(0);
			}
			seen.push(`${key}: the row says both in words, with no link`);
		}
	});
	await step('17a. Coming back to a row that has gone from its group', 'ov-cause-open', async (page, seen) => {
		await overview(page).locator('li.point .made button.link').nth(1).click();
		await expect(page.locator('.measurement-scroller')).toHaveCount(0);
		await page.route('**/corrected-mistakes/list**', (route) => route.fulfill({ json: { items: [], next_offset: null } }));
		await openSidebarLink(page);
		await expect(overview(page).locator('li.point')).toHaveCount(0);
		await expect(groupCount(page, 'cause/not_followed')).toBeFocused();
		seen.push("the row is gone and the focus is on its group's count");
	});
	await step('17b. Coming back to a row whose group has gone', 'ov-cause-open', async (page, seen) => {
		await overview(page).locator('li.point .made button.link').nth(1).click();
		await expect(page.locator('.measurement-scroller')).toHaveCount(0);
		await loseGroup(page);
		await page.route('**/corrected-mistakes/list**', (route) => route.fulfill({ json: { items: [], next_offset: null } }));
		await openSidebarLink(page);
		await expect(groupCount(page, 'cause/not_followed')).toHaveCount(0);
		await page.waitForTimeout(1_500);
		seen.push(`the focus is on: ${await page.evaluate(() => `${document.activeElement?.tagName} ${document.activeElement?.id} "${document.activeElement?.textContent?.trim().slice(0, 60)}"`)}`);
		await expect(overview(page).locator('.segment.active')).toBeFocused();
		seen.push('the group is gone and the focus is on the breakdown control');
	});
	await step('18. The table by period opens, shows a week and closes, by key', 'ov-ideal', async (page, seen) => {
		await useGrain(page, 'Weeks');
		await showPeriods(page);
		const week = trend(page).locator('button.count[data-opener="week/2026-12-14"]');
		await press(page, week, 'key');
		await isOpen(week, true);
		const list = trend(page).locator('[data-list="week/2026-12-14"]');
		await expect(list.locator('li.point').first()).toBeVisible();
		const spoken = (of: Promise<string | null>[]) => Promise.all(of);
		const [region, sorted] = await spoken([trend(page).getByRole('region').getAttribute('aria-label'), list.locator('ul').first().getAttribute('aria-label')]);
		seen.push(`spoken names: the table's region "${region}", the week's first list "${sorted}"`);
		seen.push(`the week's count says ${await week.textContent()} and ${await list.locator('li.point').count()} rows show under it`);
		await press(page, week, 'key');
		await isOpen(week, false);
		await trend(page).getByRole('button', { name: 'Hide corrections by week' }).press('Enter');
		await expect(trend(page).locator('.table-wrap table')).toHaveCount(0);
		seen.push('the table and its week opened and closed');
		await showPeriods(page);
		const older = trend(page).locator('button.count[data-opener="week/2026-11-02"]');
		await press(page, older, 'key');
		await isOpen(older, true);
		const olderList = trend(page).locator('[data-list="week/2026-11-02"]');
		await expect(olderList.locator('li.point').first()).toBeVisible();
		const button = olderList.getByRole('button', { name: /^Show all/ });
		if (await button.count()) {
			const label = (await button.textContent())?.trim();
			await press(page, button, 'key');
			await expect(olderList.getByRole('button', { name: 'Show fewer' })).toBeVisible();
			seen.push(`Nov 2 to 8: the count says ${await older.textContent()}, the button says "${label}", and ${await olderList.locator('li.point').count()} rows then show`);
			await shot(page, 'week-show-all');
		} else seen.push(`Nov 2 to 8: the count says ${await older.textContent()} and ${await olderList.locator('li.point').count()} rows show`);
	});
	await step('18b. How the chart speaks a break, on Days and on Weeks', 'ov-break-days', async (page, seen) => {
		for (const grain of ['Days', 'Weeks'] as const) {
			await useGrain(page, grain);
			await expect(trend(page).locator('h4')).toContainText(grain === 'Days' ? 'by day' : 'by week');
			await page.waitForTimeout(800);
			// Recorded only: the words are the shared chart's own.
			seen.push(`${grain}, spoken: "${await trend(page).locator('svg[role="img"]:visible').getAttribute('aria-label')}"`);
		}
	});
	await step('20a. By key: an agent is chosen and then changed, each with a group open', 'ov-cause-open', async (page, seen) => {
		for (const name of [AGENT, WRITER]) {
			await chooseAgent(page, name, 'key');
			await expect(openGroups(page)).toHaveCount(0);
			const first = counts(page).first();
			await press(page, first, 'key');
			await isOpen(first, true);
			seen.push(`${name}: chosen by key; the group open before closed, and a group opens by key`);
		}
	});
	await step('20b. By key: "Show all" under Agent with a group open', 'ov-agents', async (page, seen) => {
		const first = counts(page).first();
		await press(page, first, 'key');
		await isOpen(first, true);
		await press(page, overview(page).getByRole('button', { name: 'Show all 22' }), 'key');
		await expect(counts(page)).toHaveCount(22);
		await isOpen(first, true);
		await press(page, overview(page).getByRole('button', { name: 'Show fewer', exact: true }), 'key');
		await expect(counts(page)).toHaveCount(5);
		await isOpen(first, true);
		seen.push('22 agents and back to 5 by key, and the group stayed open');
	});
	await step('21. One group holding all 1,000: "Show all", then "Show fewer"', 'ov-thousand', async (page, seen) => {
		const list = overview(page).locator('[data-list="cause/not_followed"]');
		await expect(list.locator('li.point')).toHaveCount(5);
		for (const by of [pointer, 'key'] as const) {
			const started = Date.now();
			await press(page, list.getByRole('button', { name: 'Show all 1,000' }), by);
			await expect(list.locator('li.point')).toHaveCount(1000, { timeout: 60_000 });
			const drawn = Date.now() - started;
			await press(page, list.getByRole('button', { name: 'Show fewer' }), by);
			await expect(list.locator('li.point')).toHaveCount(5);
			await expect(groupCount(page, 'cause/not_followed')).toBeFocused();
			seen.push(`by ${by}: 1,000 rows in ${drawn} ms, then 5 with the focus on the count`);
		}
	});
	await step('22. New data arrives while a group is open', 'ov-cause-open', async (page, seen) => {
		const count = groupCount(page, 'cause/not_followed');
		const rows = overview(page).locator('[data-list="cause/not_followed"] li.point');
		await expect(count).toHaveText('12');
		await expect(rows).toHaveCount(5);
		const lists = overviewLists('ov-arrived')!;
		await page.route('**/corrected-mistakes/overview**', (route) => route.fulfill({ json: overviewBody(countsBody('ov-arrived', lists), lists, 'ov-arrived', new URL(route.request().url()).searchParams.get('grain')) }));
		await page.route('**/corrected-mistakes/list**', (route) => route.fulfill({ json: listBody('ov-arrived', seeded, new URL(route.request().url())) }));
		await page.waitForTimeout(5_000);
		await expect(count).toHaveText('12');
		await expect(rows).toHaveCount(5);
		seen.push('5 s after the server holds a 13th point, the count and the rows are unchanged');
		await rows.locator('.made button.link').filter({ hasText: 'in chat' }).first().click();
		await expect(page.locator('.measurement-scroller')).toHaveCount(0);
		await openSidebarLink(page);
		await expect(count).toHaveText('13');
		await expect(overview(page).getByRole('button', { name: 'Show all 13' })).toBeVisible();
		seen.push('opened again: 13, with the group still open');
		await selectProjectScope(page, PROJECT);
		await expect(openGroups(page)).toHaveCount(0);
		seen.push('the selection changed: the group closed');
	});
	await step('23. The Points numbers are the row’s size, and the three count lines keep the spacing they have on dev', 'ov-ideal', async (page, seen) => {
		for (const by of BREAKDOWNS) {
			await chooseBreakdown(page, by);
			const sizes = await overview(page).locator('tbody tr:not(.holder)').evaluateAll((lines) => lines.map((line) => [line.querySelector('th')!, line.querySelector('button.count')!].map((el) => getComputedStyle(el).fontSize)));
			expect(sizes.length).toBeGreaterThan(0);
			for (const [label, number] of sizes) expect(number, `${by}: the number is not the row’s size`).toBe(label);
			seen.push(`${by}: ${sizes.length} rows, label and number both ${sizes[0][0]}`);
		}
		// Between the words of one line and the words of the next; a link's tap area is not words.
		const lines = await section(page).locator('.line').evaluateAll((all) => all.map((line) => {
			const style = getComputedStyle(line);
			const range = document.createRange();
			range.selectNodeContents(line);
			const boxes: DOMRect[] = [];
			const walker = document.createTreeWalker(line, NodeFilter.SHOW_TEXT);
			for (let node = walker.nextNode(); node; node = walker.nextNode()) { range.selectNodeContents(node); boxes.push(...range.getClientRects()); }
			const top = Math.min(...boxes.map((box) => box.top)), bottom = Math.max(...boxes.map((box) => box.bottom));
			return { top, bottom, above: style.paddingTop, below: style.paddingBottom, wrapped: bottom - top > 1.5 * parseFloat(style.lineHeight) };
		}));
		const gaps = lines.slice(1).map((line, index) => Math.round(line.top - lines[index].bottom));
		const wrapped = lines.filter((line) => line.wrapped).length;
		seen.push(`gaps between the count lines: ${gaps.join(', ')} px; ${wrapped} wrapped; padding above/below ${lines.map((line) => `${line.above}/${line.below}`).join(', ')}`);
		expect(gaps).toHaveLength(2);
		// dev pads a count line above only, so a wrapped line has less room under it than a one-row line.
		for (const line of lines) {
			expect(parseFloat(line.above), 'no room above a count line').toBeGreaterThan(0);
			expect(line.below, 'room was added below a count line').toBe('0px');
		}
		if (!wrapped) expect(Math.abs(gaps[0] - gaps[1]), 'the gaps differ').toBeLessThanOrEqual(1);
	});
}
