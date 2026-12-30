import path from 'node:path';
import { expect, type Page, type Route } from '@playwright/test';
import { FAILURE, madeLink, section } from '../support/corrected-mistakes-fixture';
import { openKey, showPeriods, trend, useGrain } from './corrected-overview';
import { drawn, failsRefresh, free, picked, retry, title, updates, visit } from './corrected-overview-late';

// After a Retry the figures have answered and their open lists have not. What someone who went to a row in that time keeps,
// and what someone who stayed is shown.

const LIST = '**/corrected-mistakes/list**';
const ANSWERS = { overview: '**/corrected-mistakes/overview**', trend: '**/corrected-mistakes/trend**' };
type Rows = { items: unknown[]; next_offset: number | null };

/** Notes on every frame what the first count says, which row is first in the list and where it is. The returned function stops and gives them. */
async function frames(page: Page, id: string) {
	await page.evaluate((id) => {
		const root = document.querySelector('[data-testid="measurement-corrected-mistakes"]')!;
		const store = window as unknown as { seen: { count: string; row: string | null; top: number }[]; looking: boolean };
		store.seen = []; store.looking = true;
		const look = () => {
			const row = root.querySelector(`[data-list="${id}"] li.point`);
			store.seen.push({ count: root.querySelector('.line')?.textContent?.trim() ?? '', row: row?.querySelector('[data-opener]')?.getAttribute('data-opener') ?? null, top: row?.getBoundingClientRect().top ?? 0 });
			if (store.looking) requestAnimationFrame(() => setTimeout(look));
		};
		look();
	}, id);
	return () => page.evaluate(() => {
		const store = window as unknown as { seen: { count: string; row: string | null; top: number }[]; looking: boolean };
		store.looking = false;
		return store.seen;
	});
}

export async function measureLateLists(page: Page, out: string) {
	const width = page.viewportSize()!.width;
	const say = (what: string, ...more: unknown[]) => console.log(`${width} late lists: ${what}`, ...more);
	await useGrain(page, 'Days');

	for (const part of ['overview', 'trend'] as const) for (const then of ['selects a row’s words', 'puts the focus on a row', 'stays', 'stays, and the list fails'] as const) {
		// The figures and one open list, the last refresh of both figures failed.
		await free(page); await page.unroute(LIST);
		const figures = page.waitForResponse(ANSWERS[part]);
		await visit(page);
		const now = await (await figures).json();
		await expect(drawn(page)).toBeVisible({ timeout: 30_000 });
		if (part === 'trend') await showPeriods(page);
		const id = part === 'overview' ? 'cause/not_followed' : await trend(page).locator('button.count[data-opener^="day/"]').last().getAttribute('data-opener') as string;
		const answered = page.waitForResponse(LIST);
		await openKey(page, id);
		const rows = await (await answered).json() as Rows;
		const listed = section(page).locator(`[data-list="${id}"] li.point`), row = listed.first();
		const total = await listed.count();
		const link = await madeLink(row).getAttribute('data-opener') as string;
		await failsRefresh(page);

		// The figures answer the Retry at once with others. The list waits, and its answer has no more the row they go to.
		const { promise, resolve: answer } = Promise.withResolvers<void>();
		const fails = then === 'stays, and the list fails';
		await page.route(LIST, async (route: Route) => { await promise; await (fails ? route.fulfill({ status: 500, json: FAILURE }) : route.fulfill({ json: { items: rows.items.slice(1), next_offset: null } })); });
		await free(page);
		const others = part === 'overview' ? { ...now, waiting: now.waiting + 40 } : { ...now, periods: now.periods.map((period: { corrections: number }) => ({ ...period, corrections: period.corrections + 3 })) };
		await page.route(ANSWERS[part], (route) => route.fulfill({ json: others }));
		const asked = page.waitForRequest(LIST);
		await retry(page, '.old').click();
		await asked;
		await page.waitForTimeout(500);
		const figure = part === 'overview' ? section(page).locator('.line').first() : section(page).locator(`button.count[data-opener="${id}"]`);
		const said = await figure.textContent();

		if (then.startsWith('stays')) {
			const stop = await frames(page, id);
			answer();
			if (fails) {
				await expect(retry(page, '.old')).toBeFocused();
				await expect(listed).toHaveCount(total);
			} else {
				await expect(section(page).locator('.old .read-failed')).toHaveCount(0);
				await expect(title(page)).toBeFocused();
				await expect(section(page).locator(`button[data-opener="${link}"]`)).toHaveCount(0);
			}
			if (part === 'overview') {
				await expect(figure).toContainText(String(others.waiting));
				const seen = new Set((await stop()).map(({ count, row }) => `${count} | ${row}`));
				say(`${part}, ${then}: different frames of count and first row`, seen.size);
				expect(seen.size, 'the counts and the rows were not drawn together').toBe(2);
			} else { await stop(); say(`${part}, ${then}: as expected`); }
			continue;
		}
		await row.evaluate((el) => el.scrollIntoView({ block: 'center', behavior: 'instant' }));
		if (then === 'puts the focus on a row') await madeLink(row).focus();
		else await row.evaluate((el) => getSelection()!.selectAllChildren(el));
		const words = await picked(page);
		if (then !== 'puts the focus on a row') expect(words).not.toBe('');
		const stop = await frames(page, id);
		answer();
		await expect(updates(page)).toBeAttached();
		await page.waitForTimeout(1_000);
		const seen = await stop();
		const tops = seen.map(({ top }) => top), moved = Math.round((Math.max(...tops) - Math.min(...tops)) * 10) / 10;
		say(`${part}, ${then}: offered, the row moved`, moved);
		expect(moved, 'the row they went to moved').toBeLessThanOrEqual(1);
		expect(new Set(seen.map(({ row }) => row)).size, 'the row was replaced').toBe(1);
		await expect(listed).toHaveCount(total);
		expect(await figure.textContent()).toBe(said);
		expect(await picked(page), 'the selection was lost').toBe(words);
		if (then === 'puts the focus on a row') await expect(madeLink(row)).toBeFocused();

		await updates(page).click();
		await expect(section(page).locator(`button[data-opener="${link}"]`)).toHaveCount(0);
		await expect(section(page).locator('.old .read-failed')).toHaveCount(0);
	}
	await free(page); await page.unroute(LIST);

	// A Retry that fails after they went to a row moves nothing either.
	await visit(page);
	await expect(drawn(page)).toBeVisible({ timeout: 30_000 });
	await openKey(page, 'cause/not_followed');
	await failsRefresh(page);
	const { promise, resolve: answer } = Promise.withResolvers<void>();
	await free(page);
	for (const address of Object.values(ANSWERS)) await page.route(address, async (route) => { await promise; await route.fulfill({ status: 500, json: FAILURE }); });
	await retry(page, '.old').click();
	// What is on the page for as long as an answer does not come.
	await page.waitForTimeout(1_500);
	await title(page).evaluate((el) => el.scrollIntoView({ block: 'start', behavior: 'instant' }));
	await page.screenshot({ path: path.join(out, `late-lists-waiting-${width}.png`) });
	say('while no answer comes, the line says', await section(page).locator('.old').textContent());
	const row = section(page).locator('[data-list="cause/not_followed"] li.point').first();
	await row.evaluate((el) => { el.scrollIntoView({ block: 'center', behavior: 'instant' }); getSelection()!.selectAllChildren(el); });
	const words = await picked(page);
	const stop = await frames(page, 'cause/not_followed');
	answer();
	await page.waitForTimeout(1_500);
	const tops = (await stop()).map(({ top }) => top), moved = Math.round((Math.max(...tops) - Math.min(...tops)) * 10) / 10;
	say('Retry fails after they went to a row: the row moved', moved);
	expect(moved).toBeLessThanOrEqual(1);
	expect(await picked(page)).toBe(words);
	await expect(retry(page, '.old')).toBeAttached();
	await free(page);
}
