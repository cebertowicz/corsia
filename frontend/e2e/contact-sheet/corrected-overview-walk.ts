import { expect, type Page } from '@playwright/test';
import { AGENT, countButton, countsBody, FAILURE, leaveDocument, listBody, openSidebarLink, PROJECT, section, WRITER, type Seeded } from '../support/corrected-mistakes-fixture';
import { PLANNER, sampleAgentId } from '../support/corrected-overview-sample';
import { overviewBody, overviewLists } from '../support/corrected-overview-fixture';
import { chooseAgent, everyCount, isOpen, press, thereAndBack, whatIsOpen, type From } from '../support/corrected-overview-presses';
import { selectProjectScope } from '../support/measurement-fixture';
import type { openState } from './corrected-mistakes';
import { chooseBreakdown, groupCount, openKey, overview, showPeriods, trend, useGrain } from './corrected-overview';

// The press walk of the overview: every exit, by mouse or touch and then by keyboard. Its steps run inside the list's
// walk, so they share its browser, recording and report. An assertion is what the design says; where it does not say,
// the step records what happened under "not settled".

type Step = (name: string, state: string, run: (page: Page, seen: string[], drop: Awaited<ReturnType<typeof openState>>) => Promise<void>, reduced?: boolean) => Promise<void>;

const BREAKDOWNS = ['Cause', 'Resolution', 'Agent'] as const;
const counts = (page: Page) => overview(page).locator('tbody button.count');
const openGroups = (page: Page) => overview(page).locator('button.count[aria-expanded="true"]');
const option = (page: Page, name: string) => overview(page).getByRole('radio', { name, exact: true });

const task = (key: string): From => ({ key, name: 'Q3 supplier letter', kind: 'task' });
const file = (key: string): From => ({ key, name: 'client-letters.md', kind: 'document' });
const workflow = (key: string): From => ({ key, name: 'Written into a workflow', kind: 'document' });
const lesson = (key: string): From => ({ key, name: 'Saved as a lesson', kind: 'document' });
/** The point's own first line, on one made in a chat. */
const chat = (key: string): From => ({ key, name: 'in chat', kind: 'chat' });
/** A task, a file, a workflow, a lesson and a point's own first line from each kind of list. */
const ORIGINS: { id: string; what: string; by: 'Cause' | 'Resolution' | 'Agent' | 'week'; from: From[] }[] = [
	{ id: '12a', what: 'a cause', by: 'Cause', from: [task('cause/not_followed'), file('cause/not_followed'), workflow('cause/process_gap'), lesson('cause/rule_gap'), chat('cause/not_followed')] },
	{ id: '12b', what: 'an ending', by: 'Resolution', from: [task('ended/instruction'), file('ended/instruction'), workflow('ended/workflow'), lesson('ended/lesson'), chat('ended/instruction')] },
	{ id: '12c', what: 'an agent', by: 'Agent', from: [task(`agent/${sampleAgentId(WRITER)}`), file(`agent/${sampleAgentId(WRITER)}`), workflow(`agent/${sampleAgentId(PLANNER)}`), lesson(`agent/${sampleAgentId(PLANNER)}`), chat(`agent/${sampleAgentId(PLANNER)}`)] },
	{ id: '12d', what: 'a week', by: 'week', from: [task('week/2026-12-14'), file('week/2026-12-14'), workflow('week/2026-11-09'), lesson('week/2026-11-09'), chat('week/2026-12-14')] },
];

/** The reads answer as if every point under "didn't follow it" had gone since the page was left. */
async function loseGroup(page: Page) {
	const lists = overviewLists('ov-ideal')!;
	const rest = { ...lists, sorted: lists.sorted.filter((item) => item.cause !== 'not_followed') };
	await page.route('**/corrected-mistakes/overview**', (route) => route.fulfill({ json: overviewBody(countsBody('ov-ideal', rest), rest, 'ov-ideal', new URL(route.request().url()).searchParams.get('grain')) }));
}

export async function overviewWalk(step: Step, narrow: boolean, shot: (page: Page, name: string) => Promise<unknown>, seeded: Seeded) {
	const pointer = narrow ? 'tap' : 'click';
	await step('11. Every group of every breakdown opens and closes', 'ov-ideal', async (page, seen) => {
		for (const by of BREAKDOWNS) { await chooseBreakdown(page, by); await everyCount(page, counts(page), seen, narrow); }
	});
	await step('11a. Each of the three counts opens and closes', 'ov-ideal', async (page, seen) => {
		await everyCount(page, section(page).locator('button.count[data-opener="waiting"], button.count[data-opener="sorted"], button.count[data-opener="set_aside"]'), seen, narrow);
	});
	await step('11b. "Show all" and "Show fewer" in a group', 'ov-cause-open', async (page, seen) => {
		for (const by of [pointer, 'key'] as const) {
			await press(page, overview(page).getByRole('button', { name: 'Show all 12' }), by);
			await expect(overview(page).locator('li.point')).toHaveCount(12);
			await press(page, overview(page).getByRole('button', { name: 'Show fewer' }), by);
			await expect(overview(page).locator('li.point')).toHaveCount(5);
			await expect(groupCount(page, 'cause/not_followed')).toBeFocused();
			seen.push(`by ${by}: all 12, then 5 with the focus on the group's count`);
		}
	});
	await step('11c. "Show all" and "Show fewer" under Agent', 'ov-agents', async (page, seen) => {
		const all = overview(page).getByRole('button', { name: 'Show all 22' });
		const fewer = overview(page).getByRole('button', { name: 'Show fewer', exact: true });
		const focused = () => page.evaluate(() => document.activeElement?.textContent?.trim().slice(0, 40) || document.activeElement?.tagName);
		for (const by of [pointer, 'key'] as const) {
			await expect(counts(page)).toHaveCount(5);
			await press(page, all, by);
			await expect(counts(page)).toHaveCount(22);
			await press(page, fewer, by);
			await expect(counts(page)).toHaveCount(5);
			seen.push(`by ${by}: 22 agents, then 5; not settled: the focus is then on "${await focused()}"`);
		}
		await press(page, all, pointer);
		const last = counts(page).nth(21);
		await press(page, last, pointer);
		await isOpen(last, true);
		await press(page, fewer, pointer);
		await expect(counts(page)).toHaveCount(5);
		await press(page, all, pointer);
		seen.push(`not settled: a group open under an agent that "Show fewer" hid is ${await counts(page).nth(21).getAttribute('aria-expanded') === 'true' ? 'still open' : 'closed'} when all are shown again`);
	});
	await step('11d. Open groups stay open when the breakdown is switched', 'ov-ideal', async (page, seen) => {
		const keys = { Cause: 'cause/not_followed', 'Resolution': 'ended/instruction', Agent: `agent/${sampleAgentId(AGENT)}` };
		for (const by of BREAKDOWNS) { await chooseBreakdown(page, by); await openKey(page, keys[by]); }
		for (const how of [pointer, 'key'] as const) for (const by of BREAKDOWNS) {
			await press(page, option(page, by), how);
			await isOpen(groupCount(page, keys[by]), true);
			await expect(overview(page).locator(`[data-list="${keys[by]}"] li.point`).first()).toBeVisible();
			seen.push(`back on ${by} by ${how}: ${keys[by]} is still open`);
		}
	});
	for (const origin of ORIGINS) await step(`${origin.id}. From ${origin.what}, a task, a file, a workflow, a lesson and a point’s first line open, and coming back keeps the place`, 'ov-ideal', async (page, seen) => {
		await useGrain(page, 'Weeks');
		if (origin.by === 'week') await showPeriods(page);
		else await chooseBreakdown(page, origin.by);
		for (const from of origin.from) for (const by of [pointer, 'key'] as const) {
			await thereAndBack(page, seen, from, by, narrow);
			if (origin.by === 'week') await expect(trend(page).getByRole('button', { name: 'Hide corrections by week' })).toBeVisible();
		}
	});
	await step('13. Workflows is pressed', 'ov-whole', async (page, seen) => {
		for (const by of [pointer, 'key'] as const) {
			await press(page, section(page).getByRole('button', { name: 'Workflows', exact: true }), by);
			await expect(page.locator('#workflows-title')).toBeFocused();
			seen.push(`by ${by}: the page went to Workflows and its heading has the focus`);
		}
		await shot(page, 'workflows');
	});
	await step('14a. Days or Weeks changes with things open', 'ov-table-open', async (page, seen) => {
		await openKey(page, 'cause/not_followed');
		await press(page, countButton(page, 'waiting'), pointer);
		await isOpen(countButton(page, 'waiting'), true);
		seen.push(`before: ${await whatIsOpen(page)}`);
		for (const [grain, by] of [['Days', pointer], ['Weeks', 'key']] as const) {
			await press(page, page.getByRole('group', { name: 'Grain' }).getByRole('button', { name: grain, exact: true }), by);
			await expect(trend(page).locator('h4')).toContainText(grain === 'Days' ? 'by day' : 'by week');
			await page.waitForTimeout(800);
			// Only the trend changes; the counts and the breakdown keep theirs.
			await isOpen(groupCount(page, 'cause/not_followed'), true);
			await isOpen(countButton(page, 'waiting'), true);
			await expect(option(page, 'Cause')).toHaveAttribute('aria-checked', 'true');
			seen.push(`${grain}: the group and the count stayed open. Not settled, the table by period and its open week: ${await whatIsOpen(page)}`);
			await shot(page, `grain-${grain}`);
		}
	});
	await step('14b. The project changes with things open', 'ov-table-open', async (page, seen) => {
		await openKey(page, 'cause/not_followed');
		await chooseBreakdown(page, 'Resolution');
		await openKey(page, 'ended/instruction');
		await press(page, countButton(page, 'waiting'), pointer);
		await isOpen(countButton(page, 'waiting'), true);
		seen.push(`before: ${await whatIsOpen(page)}`);
		await selectProjectScope(page, PROJECT);
		await expect(openGroups(page)).toHaveCount(0);
		await isOpen(countButton(page, 'waiting'), false);
		await expect(section(page).locator('.refreshing.on')).toHaveCount(0);
		await page.waitForTimeout(800);
		seen.push('the open groups and count closed');
		seen.push(`not settled, the chosen breakdown and the table by period: ${await whatIsOpen(page)}`);
		await shot(page, 'project-changed');
	});
	await step('14c. The agent is chosen, changed and removed with things open', 'ov-ideal', async (page, seen) => {
		await press(page, countButton(page, 'waiting'), pointer);
		await chooseBreakdown(page, 'Agent');
		await openKey(page, `agent/${sampleAgentId(WRITER)}`);
		await showPeriods(page);
		await openKey(page, 'week/2026-12-14');
		seen.push(`before: ${await whatIsOpen(page)}`);
		await chooseAgent(page, AGENT, pointer);
		await expect(option(page, 'Agent')).toHaveCount(0);
		await expect(option(page, 'Cause')).toHaveAttribute('aria-checked', 'true');
		await expect(openGroups(page)).toHaveCount(0);
		await isOpen(countButton(page, 'waiting'), false);
		seen.push(`${AGENT}: no Agent option, Cause shows, groups and counts closed. Not settled, the table by period: ${await whatIsOpen(page)}`);
		await shot(page, 'agent-chosen');
		await openKey(page, 'cause/rule_gap');
		await chooseAgent(page, WRITER, 'key');
		await expect(openGroups(page)).toHaveCount(0);
		seen.push(`changed to ${WRITER}: the group closed; ${await whatIsOpen(page)}`);
		await openKey(page, 'cause/not_followed');
		await press(page, page.getByRole('button', { name: 'Remove agent filter' }), 'key');
		await expect(option(page, 'Agent')).toBeVisible();
		await expect(openGroups(page)).toHaveCount(0);
		await page.waitForTimeout(800);
		seen.push(`agent removed: the Agent option is back and the group closed. Not settled, which breakdown shows: ${await whatIsOpen(page)}`);
	});
	/** Fails the next three reads of `path`; the first is held so the row can be measured before the failure is said. */
	async function failThrice(page: Page, path: string) {
		const reads = { count: 0 };
		await page.route(`**/corrected-mistakes/${path}**`, async (route) => {
			const nth = reads.count++;
			if (nth === 0) await new Promise((done) => setTimeout(done, 4_000));
			await (nth < 3 ? route.fulfill({ status: 500, json: FAILURE }) : route.fallback());
		});
		return reads;
	}
	for (const [id, path, what, key] of [['15a', 'overview', 'counts', 'cause/not_followed'], ['15b', 'trend', 'chart', 'week/2026-12-14'], ['15c', 'list', 'group', 'cause/not_followed']] as const) await step(`${id}. The ${what} read fails three times, then works, with a row under the cursor`, 'ov-cause-open', async (page, seen) => {
		await useGrain(page, 'Weeks');
		if (path === 'trend') {
			await showPeriods(page);
			await page.evaluate(() => {
				const presses: string[] = [];
				(window as unknown as { presses: string[] }).presses = presses;
				document.addEventListener('click', (event) => { const at = event.target as HTMLElement; presses.push(`${at.tagName} ${at.dataset.opener ?? at.textContent?.trim().slice(0, 30)}`); }, true);
			});
			await openKey(page, key).catch(async (problem) => {
				seen.push(`the press on ${key} opened nothing; clicks seen: ${JSON.stringify(await page.evaluate(() => (window as unknown as { presses: string[] }).presses))}; grain ${await trend(page).locator('h4').textContent()}; alerts ${await section(page).getByRole('alert').count()}`);
				throw problem;
			});
		}
		const row = section(page).locator(`[data-list="${key}"] li.point`).first();
		let reads: { count: number };
		if (path === 'list') {
			await row.hover();
			reads = await failThrice(page, path);
			await overview(page).getByRole('button', { name: 'Show all 12' }).evaluate((el) => (el as HTMLElement).click());
		} else {
			// Leaving and coming back reads both again, with what was read before still on the page.
			await row.locator('.made button.link').first().click();
			await expect(page.locator('.measurement-scroller')).toHaveCount(0);
			reads = await failThrice(page, path);
			// The name opens a document, which on a phone covers the menu until it is left.
			if (narrow) await leaveDocument(page);
			await openSidebarLink(page);
			await expect(row).toBeVisible();
			await page.waitForTimeout(1_200);
			await row.hover();
		}
		const y = async () => Math.round((await row.boundingBox())!.y);
		const before = await y();
		await expect.poll(() => reads.count, { timeout: 30_000 }).toBeGreaterThan(0);
		// A chart already on the page stays and nothing is said (the pack's "Error, on refresh"); the counts and a list say so.
		if (path !== 'trend') await expect(section(page).getByRole('alert').first()).toBeVisible({ timeout: 30_000 });
		await page.waitForTimeout(500);
		const said = await section(page).getByRole('alert').count() ? `"${(await section(page).getByRole('alert').first().textContent())?.trim()}"` : 'nothing said';
		const during = await y();
		await shot(page, `failing-${path}`);
		await expect.poll(() => reads.count, { timeout: 120_000 }).toBeGreaterThan(3);
		await expect(section(page).getByRole('alert')).toHaveCount(0, { timeout: 30_000 });
		await page.waitForTimeout(800);
		seen.push(`${said}; three failures and a success with no press; the row moved ${during - before} px when it was said and ${(await y()) - before} px in all`);
		await shot(page, `recovered-${path}`);
	});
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
