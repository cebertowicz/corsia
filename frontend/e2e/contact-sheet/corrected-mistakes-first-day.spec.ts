import fs from 'node:fs';
import path from 'node:path';
import type { Browser, Locator, Page, Route } from '@playwright/test';
import { test, expect } from '../support/test';
import { COMMENT, countButton, CORRECTING, countsBody, FAILURE, withGroups, leaveDocument, leaveSubagentBehind, listBody, listItems, madeLink, nameLink, narrow, openAndReturn, openList, openSidebarLink, RESEARCH_CORRECTING, section, seedScope, showAll } from '../support/corrected-mistakes-fixture';
import { openState, states } from './corrected-mistakes';
import { aroundStates, groupCount } from './corrected-overview';
import { overviewEdges } from './corrected-overview-edges';
import { measureOverview, overviewMotion } from './corrected-overview-motion';
import { measureLate } from './corrected-overview-late';
import { measureLateLists } from './corrected-overview-late-lists';
import { measureRecovery } from './corrected-overview-recovery';
import { overviewWalk } from './corrected-overview-walk';

// Frames of every state of "Mistakes you corrected" at the widths it is reviewed at, then a press walk. Run through
// scripts/e2e-local with CORRECTED_OUT set to the directory the frames and the walk's report go in.
const OUT = process.env.CORRECTED_OUT ?? '';
const PARTS = (process.env.CORRECTED_PARTS ?? 'frames,walk').split(',');
test.use({ seedPerTest: true });
test.skip(!OUT, 'Runs only when an output directory is named.');

const SIZES = [{ width: 1440, height: 900 }, { width: 393, height: 852 }];
/** Tall enough that the whole section is drawn at once, so its frame is not cut by the page's scroller. */
const TALL: Record<number, number> = { 1440: 4600, 393: 7000 };
/** Seen again among the sections around it, in the window a person has. */
const AMONG = ['ideal', 'sorted', 'loading', 'error', 'empty', 'kinds', 'stale', 'returned', ...aroundStates];

async function newPage(browser: Browser, size: { width: number; height: number }, colorScheme: 'light' | 'dark', reducedMotion: 'reduce' | 'no-preference' = 'no-preference', recorded = false, mouse = false) {
	const touch = !mouse && size.width < 768;
	const context = await browser.newContext({ ...(recorded ? { recordVideo: { dir: test.info().outputDir, size } } : {}), viewport: size, isMobile: touch, hasTouch: touch, baseURL: test.info().project.use.baseURL, colorScheme, reducedMotion, locale: 'en-US', timezoneId: 'America/Los_Angeles' });
	const page = await context.newPage();
	return { page, done: () => context.close() };
}
/** The walk's steps that change something in motion are recorded, since a still can't show it. */
const RECORDED: Record<string, string> = {
	'1': 'open-close', '5a': 'message', '6a': 'cannot-reach', '6b': 'row-leaves', '7': 'heights',
	'19a': 'group-opens', '19b': 'breakdown-switch', '19c': 'period-table', '19d': 'days-weeks', '19e': 'chart-arrives', '19f': 'overview-row-leaves', '19g': 'group-opens-reduced',
};
const scroller = (page: Page) => page.locator('.measurement-scroller');
const settle = (page: Page) => page.evaluate(async () => {
	const running = () => document.getAnimations().filter((item) => item.playState === 'running' && item.effect?.getComputedTiming().iterations !== Infinity);
	for (let left = running(); left.length; left = running()) await Promise.all(left.map((item) => item.finished.catch(() => undefined)));
	await new Promise<void>((done) => requestAnimationFrame(() => requestAnimationFrame(() => done())));
});
/** Puts the section's heading near the top of the window and waits for the panels above to stop changing height. */
async function toSection(page: Page) {
	const place = () => page.evaluate(() => {
		const box = document.querySelector<HTMLElement>('.measurement-scroller')!;
		const target = document.querySelector<HTMLElement>('[data-testid="measurement-corrected-mistakes"]')!;
		box.scrollTop += target.getBoundingClientRect().top - box.getBoundingClientRect().top - 80;
		return Math.round(target.getBoundingClientRect().top);
	});
	let last = await place();
	for (let still = 0, tries = 0; still < 3 && tries < 40; tries++) {
		await page.waitForTimeout(150);
		const next = await place();
		still = next === last ? still + 1 : 0;
		last = next;
	}
}
/** Where everything the section holds, and what is under it, is in the window; and what the person has selected. */
const drawn = (page: Page) => section(page).evaluate((el) => ({
	tops: [...el.querySelectorAll('h3, .note, .line, .problem, .none, li.point'), el.nextElementSibling!].map((node) => node.getBoundingClientRect().top),
	selected: String(getSelection()),
}));
/** Selects text under the section, as someone reading there does, with the bottom of `last` near the window's top edge if it is given. */
async function readBelow(page: Page, last?: Locator) {
	await page.addStyleTag({ content: '.measurement-scroller, .measurement-scroller * { overflow-anchor: none !important }' });
	await last?.evaluate((el) => { const box = el.closest('.measurement-scroller')!; box.scrollTop += el.getBoundingClientRect().bottom - box.getBoundingClientRect().top - 40; });
	await section(page).evaluate((el) => getSelection()!.selectAllChildren(el.nextElementSibling!.querySelector('h2, h3, p')!));
	await settle(page);
	const before = await drawn(page);
	expect(before.selected, 'nothing was selected under the section').not.toBe('');
	return before;
}
/** Reads a height on every frame while `press` runs and for a while after, and gives the different ones in order. */
async function heightsOver(page: Page, selector: string, press: () => Promise<void>) {
	await page.evaluate((target) => {
		const el = document.querySelector<HTMLElement>(target)!;
		const seen = window as unknown as { heights: number[]; looking: boolean };
		seen.heights = []; seen.looking = true;
		const look = () => { seen.heights.push(Math.round(el.getBoundingClientRect().height)); if (seen.looking) requestAnimationFrame(look); };
		requestAnimationFrame(look);
	}, selector);
	await press();
	await page.waitForTimeout(700);
	return await page.evaluate(() => {
		const seen = window as unknown as { heights: number[]; looking: boolean };
		seen.looking = false;
		return seen.heights.filter((value, index, all) => value !== all[index - 1]);
	});
}
/** Notes where the row whose first link is `opener` is drawn on every frame. The returned function stops and gives the different places in order. */
async function follow(page: Page, opener: string) {
	await page.evaluate((name) => {
		const el = document.querySelector(`[data-opener="${name}"]`)!;
		const seen = window as unknown as { tops: number[]; looking: boolean };
		seen.tops = []; seen.looking = true;
		const look = () => { seen.tops.push(Math.round(el.getBoundingClientRect().top)); if (seen.looking) requestAnimationFrame(look); };
		requestAnimationFrame(look);
	}, opener);
	return () => page.evaluate(() => {
		const seen = window as unknown as { tops: number[]; looking: boolean };
		seen.looking = false;
		return seen.tops.filter((value, index, all) => value !== all[index - 1]);
	});
}
/** How far up and down from its middle a button takes a tap, and how tall it is drawn. */
const tapArea = (button: Locator) => button.evaluate((el) => {
	const at = el.getBoundingClientRect(), x = at.left + at.width / 2, middle = at.top + at.height / 2;
	const hit = (y: number) => !!document.elementFromPoint(x, y)?.closest('button')?.isSameNode(el);
	let up = 0, down = 0;
	while (hit(middle - up - 1)) up += 1;
	while (hit(middle + down + 1)) down += 1;
	return { drawn: at.height, up, down, middle };
});
/** Every run of text drawn past the section's edges, which would be cut or would scroll sideways, and every label that wraps. Text is
 * measured, not boxes: a short link's tap area is wider than its words on purpose. */
const tooWide = (page: Page) => section(page).evaluate((el) => {
	const edge = el.getBoundingClientRect();
	const found: string[] = [];
	const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
	for (let node = walker.nextNode(); node; node = walker.nextNode()) {
		if (!node.textContent?.trim() || node.parentElement?.closest('.sr-only, .refreshing')) continue;
		const range = document.createRange();
		range.selectNodeContents(node);
		const lines = [...range.getClientRects()].filter((rect) => rect.width > 0);
		if (lines.some((rect) => rect.right > edge.right + 1 || rect.left < edge.left - 1)) found.push(`past the edge: ${node.textContent.trim()}`);
		if (node.parentElement?.tagName === 'DT' && new Set(lines.map((rect) => Math.round(rect.top))).size > 1) found.push(`label wraps: ${node.textContent.trim()}`);
	}
	return found;
});

if (PARTS.includes('frames')) for (const size of SIZES) for (const scheme of ['light', 'dark'] as const) {
	test(`frames ${size.width} ${scheme}`, async ({ browser, request }) => {
		test.setTimeout(1_500_000);
		const seeded = await seedScope(request);
		const failed: string[] = [];
		fs.mkdirSync(OUT, { recursive: true });
		for (const state of states) {
			const mouse = state === 'ov-count-hover' || state === 'ov-count-press';
			const { page, done } = await newPage(browser, size, scheme, 'no-preference', false, mouse);
			const name = `${state}-${size.width}-${scheme}`;
			try {
				const among = AMONG.includes(state);
				await openState(page, seeded, state, among);
				// A count the state pressed would otherwise keep its hover tint in the frame.
				await page.mouse.move(0, 0);
				if (among) {
					if (state !== 'returned') await toSection(page);
					await settle(page);
					await page.screenshot({ path: path.join(OUT, `page-${name}.png`) });
				}
				await page.setViewportSize({ width: size.width, height: TALL[size.width] });
				await settle(page);
				const wide = await tooWide(page);
				if (wide.length) failed.push(`${name}: wider than its box: ${wide.join(', ')}`);
				if (mouse) {
					await groupCount(page, 'cause/not_followed').hover();
					await settle(page);
				}
				if (state === 'ov-count-press') await page.mouse.down();
				await section(page).screenshot({ path: path.join(OUT, `${name}.png`) });
				// The whole page in one picture, to judge length and to see the neighbours beside the section.
				if (aroundStates.includes(state)) await page.screenshot({ path: path.join(OUT, `whole-${name}.png`) });
			} catch (error) {
				failed.push(`${name}: ${String((error as Error).message ?? error).split('\n')[0]}`);
			} finally { await done(); }
		}
		fs.writeFileSync(path.join(OUT, `frames-${size.width}-${scheme}.txt`), failed.length ? failed.join('\n') : `all ${states.length} states drawn`);
		expect(failed, failed.join(' | ')).toEqual([]);
	});
}

if (PARTS.includes('proof')) for (const size of [...SIZES, { width: 768, height: 900 }]) {
	test(`overview proof ${size.width}`, async ({ browser, request }) => {
		test.setTimeout(600_000);
		const seeded = await seedScope(request);
		const { page, done } = await newPage(browser, size, 'light');
		try {
			await openState(page, seeded, 'ov-ideal', true);
			await settle(page);
			await measureOverview(page);
		} finally { await done(); }
		if (size.width === 768) return;
		for (const preference of ['no-preference', 'reduce'] as const) {
			const { page, done } = await newPage(browser, size, 'light', preference, true);
			try {
				await openState(page, seeded, 'ov-trend-failed', true);
				await toSection(page);
				await settle(page);
				for (const anchored of [true, false]) await measureRecovery(page, preference === 'reduce', anchored);
			} finally {
				await done();
				await page.video()?.saveAs(path.join(OUT, `motion-recovery-${size.width}-${preference}.webm`));
			}
		}
	});
	if (size.width !== 768) for (const [name, measure] of [['late proof', measureLate], ['late lists proof', measureLateLists]] as const) test(`${name} ${size.width}`, async ({ browser, request }) => {
		test.setTimeout(600_000);
		const seeded = await seedScope(request);
		fs.mkdirSync(OUT, { recursive: true });
		const { page, done } = await newPage(browser, size, 'light');
		page.setDefaultTimeout(20_000);
		try {
			await openState(page, seeded, 'ov-ideal', true);
			await toSection(page);
			await settle(page);
			await measure(page, OUT);
		} catch (error) {
			await page.screenshot({ path: path.join(OUT, `${name.replaceAll(' ', '-')}-failed-${size.width}.png`) }).catch(() => undefined);
			throw error;
		} finally { await done(); }
	});
}

if (PARTS.includes('walk')) for (const size of SIZES) {
	test(`walk ${size.width}`, async ({ browser, request }) => {
		test.setTimeout(1_500_000);
		const seeded = await seedScope(request);
		fs.mkdirSync(OUT, { recursive: true });
		const shot = (page: Page, name: string) => page.screenshot({ path: path.join(OUT, `walk-${name}-${size.width}.png`) });
		const report: string[] = [];
		const only = process.env.CORRECTED_STEPS?.split(',');
		const failed: string[] = [];
		const step = async (name: string, state: string, run: (page: Page, seen: string[], drop: Awaited<ReturnType<typeof openState>>) => Promise<void>, reduced = false) => {
			if (only && !only.includes(name.split('.')[0])) return;
			const seen: string[] = [];
			const errors: string[] = [];
			const recording = RECORDED[name.split('.')[0]];
			const { page, done } = await newPage(browser, size, 'light', reduced ? 'reduce' : 'no-preference', !!recording);
			page.on('pageerror', (error) => errors.push(String(error)));
			// An action with no limit would wait out the whole walk, and the report would never say which.
			page.setDefaultTimeout(20_000);
			let problem = '';
			try {
				const drop = await openState(page, seeded, state, true);
				await toSection(page);
				await run(page, seen, drop);
			} catch (error) {
				problem = String((error as Error).message ?? error).split('\n').slice(0, 6).join(' / ');
				await shot(page, `failed-${failed.length}`).catch(() => undefined);
			} finally { await done(); }
			if (recording) await page.video()?.saveAs(path.join(OUT, `motion-${recording}-${size.width}.webm`));
			if (errors.length) problem = `${problem} PAGE ERROR: ${errors.join(' | ')}`.trim();
			if (problem) failed.push(name);
			report.push([`## ${problem ? 'FAILED' : 'passed'}: ${name}`, ...seen.map((line) => `- ${line}`), ...(problem ? [`- problem: ${problem}`] : [])].join('\n'));
			fs.writeFileSync(path.join(OUT, `walk-${size.width}.md`), `${report.join('\n\n')}\n`);
		};
		const holdsFocus = async (page: Page, target: Locator, what: string) => {
			await page.waitForTimeout(350);
			expect(await target.evaluate((el) => el === document.activeElement), `${what}: focus is elsewhere`).toBe(true);
		};
		/** Presses `button`, whose read fails and takes it away: the focus goes to the Retry in `place`. */
		const failsAgain = async (page: Page, button: Locator, reads: string | RegExp, place: Locator) => {
			const fail = (route: Route) => route.fulfill({ status: 500, json: FAILURE });
			await page.route(reads, fail);
			await button.focus();
			await page.keyboard.press('Enter');
			const retry = place.getByRole('button', { name: 'Retry' });
			await expect(retry).toBeVisible();
			await holdsFocus(page, retry, 'after a press that failed');
			await page.unroute(reads, fail);
		};
		const top = async (target: Locator) => Math.round((await target.boundingBox())!.y);
		const link = (page: Page, index: number) => madeLink(listItems(page, 'sorted').nth(index));
		/** A button that took a failed line's place: all of its height takes a tap, and nothing is drawn past the section's edges. */
		const takesTap = async (page: Page, button: Locator, seen: string[]) => {
			await button.evaluate((el) => el.scrollIntoView({ block: 'center' }));
			await settle(page);
			const found = await tapArea(button);
			seen.push(`tap area at ${page.viewportSize()!.width}: ${JSON.stringify(found)}`);
			expect(Math.min(found.up, found.down), 'half the tap height').toBeGreaterThanOrEqual(found.drawn / 2 - 1);
			if (narrow(page)) expect(found.up + found.down + 1, 'tap height').toBeGreaterThanOrEqual(43);
			expect(await tooWide(page), 'wider than its box').toEqual([]);
		};

		await overviewWalk(step, size.width <= 768, shot);
		await overviewEdges(step, size.width <= 768, shot, seeded);
		await overviewMotion(step, seeded);
		await step('1. A count opens and closes by click, tap and key, and does not move', 'ideal', async (page, seen) => {
			const count = countButton(page, 'sorted');
			const at = await top(count);
			for (const by of narrow(page) ? ['click', 'tap', 'key'] as const : ['click', 'key'] as const) {
				const press = async () => {
					if (by === 'click') await count.click();
					else if (by === 'tap') await count.tap();
					else { await count.focus(); await page.keyboard.press('Enter'); }
				};
				await press();
				await expect(count).toHaveAttribute('aria-expanded', 'true');
				await expect(listItems(page, 'sorted').first()).toBeVisible();
				expect(await top(count), `${by}: the count moved on opening`).toBe(at);
				if (by !== 'tap') await holdsFocus(page, count, `${by}, opened`);
				await press();
				await expect(count).toHaveAttribute('aria-expanded', 'false');
				await expect(listItems(page, 'sorted')).toHaveCount(0);
				expect(await top(count), `${by}: the count moved on closing`).toBe(at);
				seen.push(`${by}: opened and closed, the count stayed at the same place`);
			}
		});
		await step('2. Two lists stay open together', 'ideal', async (page, seen) => {
			await openList(page, 'waiting');
			await openList(page, 'sorted');
			await expect(countButton(page, 'waiting')).toHaveAttribute('aria-expanded', 'true');
			seen.push('opening the second left the first open');
		});
		for (const reduced of [false, true]) await step(`3${reduced ? 'b' : 'a'}. A thousand points: Show all, then Show fewer${reduced ? ', with reduced motion' : ''}`, 'many', async (page, seen) => {
			// The state arrives with its list open.
			await expect(listItems(page, 'sorted')).toHaveCount(5);
			const first = listItems(page, 'sorted').first();
			const all = section(page).locator('[data-list="sorted"] button.all');
			await expect(all).toHaveText('Show all 1,000');
			await all.scrollIntoViewIfNeeded();
			const at = await top(first);
			const from = Date.now();
			await showAll(page, 'sorted');
			await expect(listItems(page, 'sorted')).toHaveCount(1000);
			await settle(page);
			seen.push(`Show all: 1,000 rows, settled ${Date.now() - from} ms after the press, from a made-up server`);
			await holdsFocus(page, listItems(page, 'sorted').nth(5), 'Show all, expected the sixth row');
			expect(await top(first), 'Show all moved the rows above').toBe(at);
			await scroller(page).evaluate((el) => { el.scrollTop += 4000; });
			await shot(page, `many${reduced ? '-reduced' : ''}`);
			await all.focus();
			await page.keyboard.press('Enter');
			await expect(listItems(page, 'sorted')).toHaveCount(5, { timeout: 20_000 });
			await holdsFocus(page, countButton(page, 'sorted'), 'Show fewer, expected the count');
			await expect(countButton(page, 'sorted')).toBeInViewport();
			seen.push('Show fewer: 5 rows, the count in view with the focus');
		}, reduced);
		await step('3c. A "Show all" that fails says so where it was pressed', 'many', async (page, seen) => {
			const list = section(page).locator('[data-list="sorted"]');
			await failsAgain(page, list.locator('button.all'), '**/corrected-mistakes/list**', list);
			await page.route('**/corrected-mistakes/list**', (route) => route.fulfill({ status: 500, json: FAILURE }));
			const says = section(page).getByText('Couldn’t load the rest of this list.');
			await expect(says).toBeInViewport();
			await expect(listItems(page, 'sorted')).toHaveCount(5);
			await settle(page);
			await shot(page, 'rest-not-loaded');
			const before = await readBelow(page, listItems(page, 'sorted').last());
			await page.unroute('**/corrected-mistakes/list**');
			const again = section(page).getByRole('button', { name: 'Show all 1,000' });
			await expect(again).toBeVisible({ timeout: 60_000 });
			await settle(page);
			expect(await drawn(page), 'its coming back moved something').toEqual(before);
			await shot(page, 'rest-ready');
			await takesTap(page, again, seen);
			await failsAgain(page, again, '**/corrected-mistakes/list**', list);
			await expect(again).toBeVisible({ timeout: 60_000 });
			await again.click();
			await expect(listItems(page, 'sorted')).toHaveCount(1000);
			await expect(says).toHaveCount(0);
			await holdsFocus(page, listItems(page, 'sorted').nth(5), 'after the button, expected the sixth row');
			seen.push('the line came under the five rows, in view; with text selected under the section it became "Show all 1,000" with no press and nothing moved; pressed, all 1,000 showed');
		});
		await step('4. A list that fails: Retry fails, then works', 'ideal', async (page, seen) => {
			await page.route('**/corrected-mistakes/list**', (route) => route.fulfill({ status: 500, json: { reference: 'K7M4QX' } }));
			const retry = section(page).getByRole('button', { name: 'Retry' });
			await countButton(page, 'sorted').click();
			await expect(section(page)).toContainText('Couldn’t load this list.');
			await retry.click();
			await expect(section(page)).toContainText('Couldn’t load this list.');
			await page.waitForTimeout(350);
			const afterFailing = await page.evaluate(() => document.activeElement !== document.body);
			await page.unroute('**/corrected-mistakes/list**');
			await retry.click();
			await expect(listItems(page, 'sorted').first()).toBeVisible();
			await expect(section(page)).not.toContainText('Couldn’t load this list.');
			await page.waitForTimeout(350);
			const afterWorking = await page.evaluate(() => document.activeElement !== document.body);
			seen.push(`focus kept after the Retry that failed: ${afterFailing}; after the one that worked: ${afterWorking}`);
			expect([afterFailing, afterWorking], 'a Retry left the focus nowhere').toEqual([true, true]);
		});
		await step('4b. Counts that could not be read again say so, and Retry reads them', 'stale', async (page, seen) => {
			const old = section(page).getByText('Couldn’t refresh.', { exact: true });
			await expect(listItems(page, 'sorted').first()).toBeVisible();
			await shot(page, 'stale');
			const retry = section(page).getByRole('button', { name: 'Retry' });
			await retry.click();
			await page.waitForTimeout(350);
			await holdsFocus(page, retry, 'after a Retry that failed');
			await page.unroute(/\/corrected-mistakes\/overview\?/);
			await retry.click();
			await expect(old).toHaveCount(0);
			await holdsFocus(page, section(page).locator('#corrected-title'), 'after a Retry that worked');
			await expect(listItems(page, 'sorted').first()).toBeVisible();
			seen.push('the old counts and the open list stayed under the line; the line left when Retry worked, and the heading took the focus');
		});
		await step('4c. When the connection comes back, what failed is read again and the row being read does not move', 'stale', async (page, seen, drop) => {
			const counts = section(page).getByText('Couldn’t refresh.', { exact: true });
			// Chromium keeps the reading place by itself; the desktop app's engine does not.
			await page.addStyleTag({ content: '.measurement-scroller, .measurement-scroller * { overflow-anchor: none !important }' });
			const row = listItems(page, 'sorted').nth(2);
			await scroller(page).hover();
			await page.mouse.wheel(0, 1);
			await row.evaluate((el) => { const box = el.closest('.measurement-scroller')!; box.scrollTop += el.getBoundingClientRect().top - box.getBoundingClientRect().top - 60; });
			await page.waitForTimeout(400);
			const exact = () => row.evaluate((el) => ({ y: el.getBoundingClientRect().top, scroll: el.closest('.measurement-scroller')!.scrollTop, ratio: devicePixelRatio }));
			let before = await exact();
			seen.push(`start: ${JSON.stringify(before)}`);
			const reconnect = async () => {
				await drop!();
				await expect(page.locator('.status-notices .notice.connection')).toBeVisible();
				drop!.restore();
			};
			const stays = async (what: string, changes: number) => {
				await expect(page.locator('.status-notices .notice.connection')).toHaveCount(0, { timeout: 60_000 });
				await page.waitForTimeout(600);
				const now = await exact();
				seen.push(`${what}: ${JSON.stringify(now)}`);
				// The browser scrolls by whole pixels and lines are not whole pixels tall, so each change can be half a pixel out.
				expect(Math.abs(now.y - before.y), `${what}: the row moved`).toBeLessThanOrEqual(changes / 2 + 0.01);
				before = now;
			};
			await page.route('**/corrected-mistakes/list**', (route) => route.fulfill({ status: 500, json: FAILURE }));
			await page.unroute(/\/corrected-mistakes\/overview\?/);
			await reconnect();
			await section(page).evaluate((el) => {
				const said = el.querySelector('.old [role="alert"]');
				(window as unknown as { gone: number }).gone = 0;
				new MutationObserver(() => { if (el.querySelector('.old [role="alert"]') !== said) (window as unknown as { gone: number }).gone += 1; }).observe(el.querySelector('.old')!, { childList: true, subtree: true });
			});
			await page.waitForTimeout(66_000);
			expect(await page.evaluate(() => (window as unknown as { gone: number }).gone), 'the line left or was said again while the list still failed').toBe(0);
			await stays('the counts work and the open list still fails, over several tries', 0);
			await page.unroute('**/corrected-mistakes/list**');
			await reconnect();
			await expect(counts).toHaveCount(0, { timeout: 60_000 });
			await stays('the line left', 0);
			seen.push('no press was needed; the line stayed steady until everything could be read, and the row did not move');
		});
		for (const by of ['button', 'count'] as const) await step(`4${by === 'button' ? 'd' : 'f'}. A failed list between two open ones offers itself with no press, nothing moves, and its ${by} opens it`, 'ideal', async (page, seen) => {
			// One of the two at the narrowest phone, where the line's text wraps.
			if (narrow(page) && by === 'count') await page.setViewportSize({ width: 320, height: page.viewportSize()!.height });
			await openList(page, 'waiting');
			await page.route('**/corrected-mistakes/list?*list=sorted*', (route) => route.fulfill({ status: 500, json: FAILURE }));
			await countButton(page, 'sorted').click();
			await expect(section(page).getByText('Couldn’t load this list.')).toBeVisible();
			await openList(page, 'set_aside');
			const before = await readBelow(page, listItems(page, 'waiting').last());
			await page.unroute('**/corrected-mistakes/list?*list=sorted*');
			const show = section(page).getByRole('button', { name: /^Show this list: / });
			await expect(show).toBeVisible({ timeout: 60_000 });
			await settle(page);
			expect(await drawn(page), 'the button moved something').toEqual(before);
			await shot(page, `list-ready-${by}`);
			await takesTap(page, show, seen);
			if (by === 'button') {
				await failsAgain(page, show, '**/corrected-mistakes/list?*list=sorted*', section(page).locator('[data-list="sorted"]'));
				await expect(show).toBeVisible({ timeout: 60_000 });
			}
			await (by === 'button' ? show : countButton(page, 'sorted')).click();
			await expect(listItems(page, 'sorted').first()).toBeVisible();
			await expect(show).toHaveCount(0);
			await holdsFocus(page, countButton(page, 'sorted'), `after its ${by}`);
			seen.push(`"Show this list" took the line's place and nothing moved; its ${by} opened the list, and the count has the focus`);
		});
		await step('4e. Counts that could not be read again: nothing moves when that is said, nor when it is over, with no press', 'ideal', async (page, seen) => {
			await page.addStyleTag({ content: '.measurement-scroller, .measurement-scroller * { overflow-anchor: none !important }' });
			const places = () => section(page).evaluate((el) => [...el.querySelectorAll('h3, .note, .line'), el.nextElementSibling!].map((node) => node.getBoundingClientRect().top - el.getBoundingClientRect().top));
			const before = await places();
			await page.route(/\/corrected-mistakes\/overview\?/, (route) => route.fulfill({ status: 500, json: FAILURE }));
			if (narrow(page)) await page.getByRole('button', { name: /^Toggle sidebar/ }).click();
			await page.getByRole('navigation', { name: 'Global' }).getByRole('button', { name: 'Activity' }).click();
			await expect(section(page)).toHaveCount(0);
			await openSidebarLink(page);
			const says = section(page).getByText('Couldn’t refresh.', { exact: true });
			await expect(says).toBeVisible();
			await toSection(page);
			await settle(page);
			expect(await places(), 'saying so moved something').toEqual(before);
			await shot(page, 'counts-old');
			await page.waitForTimeout(21_000);
			await expect(says, 'the line left while the read still failed').toBeVisible();
			await page.unroute(/\/corrected-mistakes\/overview\?/);
			await expect(says).toHaveCount(0, { timeout: 60_000 });
			await settle(page);
			expect(await places(), 'its leaving moved something').toEqual(before);
			seen.push(`the heading, the notes, the counts and the section below kept their places both times; the line left with no press`);
		});
		await step('4g. Counts and rows that changed wait for a press, and a failed list is not opened by it', 'stale', async (page, seen) => {
			await page.route('**/corrected-mistakes/list?*list=waiting*', (route) => route.fulfill({ status: 500, json: FAILURE }));
			await countButton(page, 'waiting').click();
			await expect(section(page).getByText('Couldn’t load this list.')).toBeVisible();
			const before = await readBelow(page);
			await page.unroute(/\/corrected-mistakes\/overview\?/);
			const body = countsBody('ideal');
			await page.route(/\/corrected-mistakes\/overview\?/, (route) => route.fulfill({ json: withGroups('ideal', { ...body, set_aside: body.set_aside + 1 }) }));
			const latest = section(page).getByRole('button', { name: 'Show updates' });
			await expect(latest).toBeVisible({ timeout: 60_000 });
			await settle(page);
			expect(await drawn(page), 'the button moved something').toEqual(before);
			await toSection(page);
			await shot(page, 'updates-ready');
			await takesTap(page, latest, seen);
			await failsAgain(page, latest, /\/corrected-mistakes\/overview\?/, section(page).locator('.old'));
			await expect(latest).toBeVisible({ timeout: 60_000 });
			await latest.click();
			await expect(countButton(page, 'set_aside')).toContainText(String(body.set_aside + 1));
			await expect(latest).toHaveCount(0);
			await holdsFocus(page, section(page).locator('#corrected-title'), 'after Show updates');
			await expect(section(page).locator('[data-list="waiting"] .problem')).toHaveCount(1);
			await expect(listItems(page, 'waiting')).toHaveCount(0);
			seen.push('"Show updates" took the line\'s place and nothing moved; pressed, the new count showed, and the failed list kept its own line');
		});
		for (const width of size.width === 393 ? [393, 320] : [size.width]) await step(`4i. A first load that failed offers the corrections with no press, and nothing moves, at ${width}`, 'error', async (page, seen) => {
			await page.setViewportSize({ width, height: page.viewportSize()!.height });
			const before = await readBelow(page);
			await page.route(/\/corrected-mistakes\/overview\?/, (route) => route.fulfill({ json: withGroups('ideal', countsBody('ideal')) }));
			const show = section(page).getByRole('button', { name: 'Show your corrections' });
			await expect(show).toBeVisible({ timeout: 60_000 });
			await settle(page);
			expect(await drawn(page), 'the button moved something').toEqual(before);
			await shot(page, `first-ready-${width}`);
			await takesTap(page, show, seen);
			// It draws what was already read, so the counts are not asked for again and a server that fails now takes nothing away.
			let reads = 0;
			await page.route(/\/corrected-mistakes\/overview\?/, (route) => { reads += 1; return route.fulfill({ status: 500, json: FAILURE }); });
			await show.click();
			await expect(countButton(page, 'sorted')).toBeVisible();
			expect(reads, 'the press read the counts again').toBe(0);
			await holdsFocus(page, section(page).locator('#corrected-title'), 'after Show your corrections');
			seen.push('"Show your corrections" took the line\'s place and nothing moved; pressed, the counts showed with no new read');
		});
		for (const state of ['stale', 'empty']) await step(`4h. All of the counts' Retry takes a tap: ${state}`, state, async (page, seen) => {
			let reads = 0;
			await page.route(/\/corrected-mistakes\/overview\?/, (route) => { reads += 1; return route.fulfill({ status: 500, json: FAILURE }); });
			if (state === 'empty') {
				if (narrow(page)) await page.getByRole('button', { name: /^Toggle sidebar/ }).click();
				await page.getByRole('navigation', { name: 'Global' }).getByRole('button', { name: 'Activity' }).click();
				await expect(section(page)).toHaveCount(0);
				await openSidebarLink(page);
			}
			for (const width of narrow(page) ? [393, 320] : [1440]) {
				await page.setViewportSize({ width, height: page.viewportSize()!.height });
				const retry = section(page).locator('.old').getByRole('button', { name: 'Retry' });
				await expect(retry).toBeVisible();
				await toSection(page);
				await settle(page);
				const found = { ...await tapArea(retry), ...await retry.evaluate((el) => {
					const reference = el.closest('.old')!.querySelector('.reference')?.getBoundingClientRect().bottom ?? 0;
					const nothing = el.closest('section')!.querySelector('.nothing')?.getBoundingClientRect().top;
					return { clear: nothing === undefined ? null : nothing - reference };
				}) };
				seen.push(`${width}: ${JSON.stringify(found)}`);
				if (narrow(page)) for (const off of [-12, 0, 12]) {
					const before = reads;
					await page.touchscreen.tap((await retry.boundingBox())!.x + 10, found.middle + off);
					await expect.poll(() => reads, { message: `a tap ${off} px from the middle at ${width}` }).toBeGreaterThan(before);
					await page.waitForTimeout(400);
				}
				expect(Math.min(found.up, found.down), `half the tap height at ${width}`).toBeGreaterThanOrEqual(found.drawn / 2 - 1);
				if (narrow(page)) expect(found.up + found.down + 1, `tap height at ${width}`).toBeGreaterThanOrEqual(43);
				if (narrow(page) && found.clear !== null) expect(found.clear, `the reference and the text under it at ${width}`).toBeGreaterThanOrEqual(0);
				await shot(page, `retry-${state}-${width}`);
			}
		});
		await step('5a. A correction made in chat opens at its message, and coming back keeps the place', 'ideal', async (page, seen) => {
			await openList(page, 'waiting');
			await openList(page, 'sorted');
			await settle(page);
			const hidden = await page.locator('.app, .app .main').evaluateAll((frames) => Math.max(...frames.map((el) => el.scrollHeight - el.clientHeight)));
			expect(hidden, "the app's frame has hidden height, so it can be scrolled out of place").toBe(0);
			seen.push("the app's frame has no hidden height to scroll into");
			const opener = madeLink(listItems(page, 'waiting').first());
			await opener.scrollIntoViewIfNeeded();
			await page.waitForTimeout(200);
			const at = await top(opener);
			await opener.click();
			await expect(scroller(page)).toHaveCount(0);
			const landed = page.locator('.chat-message-landed');
			await expect(landed).toContainText(CORRECTING, { timeout: 20_000 });
			await expect(landed).toBeInViewport();
			await shot(page, 'message');
			seen.push('the chat opened at the marked message');
			await page.keyboard.press('Shift');
			await expect(page.locator('.chat-message-left')).toHaveCount(0);
			await expect(landed).toHaveCount(0);
			const read = page.locator('.message:focus');
			await expect(read).toContainText(CORRECTING);
			await expect(read).toHaveCSS('outline-style', 'none');
			seen.push('the mark left on the next key, and no focus outline came in its place');
			await openSidebarLink(page);
			await expect(countButton(page, 'sorted')).toHaveAttribute('aria-expanded', 'true');
			await holdsFocus(page, opener, 'back');
			await page.waitForTimeout(1200);
			expect(Math.abs((await top(opener)) - at), 'the pressed row moved').toBeLessThanOrEqual(1);
			seen.push('back: both lists open, the pressed row at the same height with the focus');
		});
		await step('5b. A correction made on a document opens at the comment', 'ideal', async (page, seen) => {
			await openList(page, 'sorted');
			await link(page, 0).click();
			await expect(scroller(page)).toHaveCount(0);
			await expect(page.getByText(COMMENT).first()).toBeVisible({ timeout: 20_000 });
			await page.waitForTimeout(1000);
			await shot(page, 'document');
			seen.push('the document opened with the comment shown; whether its words are readable is judged from the frame');
			if (narrow(page)) await leaveDocument(page);
			await openSidebarLink(page);
			// The same document kind with no comment to land on.
			await madeLink(listItems(page, 'sorted').filter({ hasText: 'on “Quote comparison”' }).first()).click();
			await expect(scroller(page)).toHaveCount(0);
			await expect(page.getByText('Three quotes for the autumn order').first()).toBeVisible({ timeout: 20_000 });
			await page.waitForTimeout(1000);
			await shot(page, 'document-no-comment');
			seen.push('a document with no comment to show opened as itself');
		});
		await step('5c. A correction from a Local only chat opens at its message', 'ideal', async (page, seen) => {
			await openList(page, 'sorted');
			await madeLink(listItems(page, 'sorted').filter({ hasText: 'Open it to read it.' })).click();
			await expect(scroller(page)).toHaveCount(0);
			const landed = page.locator('.chat-message-landed');
			await expect(landed).toContainText(RESEARCH_CORRECTING, { timeout: 20_000 });
			await expect(landed).toBeInViewport();
			await shot(page, 'private-message');
			seen.push('the chat opened at the marked message');
		});
		await step('5c2. A correction on a Local only document opens at the comment', 'ideal', async (page, seen) => {
			// All the server says of it: the ids, and no name, path or words.
			const row = {
				subject_key: 'private-letter', point: 1, points: 1, made_at: '2026-12-15T17:20:00+00:00', agent_id: seeded.writerThreadId, agent_name: 'Correspondence agent', private: true,
				source: { kind: 'doc_comment', thread_id: seeded.writerThreadId, artifact_id: seeded.letter.artifact_id, comment_id: seeded.letter.comment_id },
			};
			await page.route('**/corrected-mistakes/list**', (route) => route.fulfill({ json: { items: [row], next_offset: null } }));
			let lookups = 0;
			page.on('request', (sent) => { if (new URL(sent.url()).pathname === `/api/artifacts/${seeded.letter.artifact_id}`) lookups += 1; });
			await openList(page, 'sorted');
			await settle(page);
			expect(lookups, 'the document was looked up before the press').toBe(0);
			await expect(section(page)).not.toContainText(seeded.letter.title);
			await link(page, 0).click();
			await expect(scroller(page)).toHaveCount(0);
			await expect(page.getByText(COMMENT).first()).toBeVisible({ timeout: 20_000 });
			await page.waitForTimeout(1000);
			await shot(page, 'private-document');
			seen.push('nothing asked for the document until the press; then it opened with the comment shown');
			if (narrow(page)) await leaveDocument(page);
			await openSidebarLink(page);
			await expect(section(page)).toContainText('Open it to read it.');
			await expect(section(page)).not.toContainText(seeded.letter.title);
			seen.push('back: the row still says nothing of the document');
		});
		await step('5d. A message that is no longer in its chat is said', 'ideal', async (page, seen) => {
			const gone = {
				subject_key: 'gone', point: 1, points: 1, made_at: '2026-12-15T17:20:00+00:00', agent_id: seeded.threadId, agent_name: 'Research agent', private: false,
				source: { kind: 'message', thread_id: seeded.threadId, message_id: 'not-there', seq: 1 }, went_wrong: 'I listed six sources without saying when each was published.', about: [], instruction_file: null, outcome: 'fixed',
			};
			await page.route('**/corrected-mistakes/list**', (route) => route.fulfill({ json: { items: [gone], next_offset: null } }));
			await openList(page, 'sorted');
			await link(page, 0).click();
			await expect(page.locator('.toast')).toContainText('That message is no longer in this chat, so only the chat was opened.', { timeout: 20_000 });
			await expect(page.locator('.toast')).toHaveCSS('opacity', '1');
			await shot(page, 'missing');
			seen.push('the notice was shown over the chat');
		});
		await step('5d2. A chat whose messages cannot be loaded is not said to have lost the message, and its Retry goes to it', 'ideal', async (page, seen) => {
			await openList(page, 'waiting');
			await page.route('**/api/threads/*/messages?**', (route) => route.fulfill({ status: 500, json: FAILURE }));
			await madeLink(listItems(page, 'waiting').first()).click();
			const retry = page.getByRole('button', { name: 'Retry loading this chat' });
			await expect(retry).toBeVisible({ timeout: 20_000 });
			await page.waitForTimeout(800);
			await expect(page.locator('.toast').filter({ hasText: 'no longer in this chat' })).toHaveCount(0);
			await shot(page, 'chat-not-loaded');
			await page.unroute('**/api/threads/*/messages?**');
			await retry.click();
			const landed = page.locator('.chat-message-landed');
			await expect(landed).toContainText(CORRECTING, { timeout: 20_000 });
			await expect(landed).toBeInViewport();
			seen.push('only the chat said it could not load; after its Retry the chat went to the marked message');
		});
		await step('5e. After "Show all" under About, coming back keeps the place, with a correction that came in meanwhile', 'ideal', async (page, seen) => {
			let came = false;
			await page.route('**/corrected-mistakes**', async (route) => {
				const url = new URL(route.request().url());
				if (url.pathname.endsWith('/trend')) return route.fallback();
				const counts = countsBody('ideal');
				if (!url.pathname.endsWith('/list')) return route.fulfill({ json: withGroups('ideal', came ? { ...counts, sorted_points: counts.sorted_points + 1, sorted_corrections: counts.sorted_corrections + 1 } : counts) });
				const body = listBody('ideal', seeded, url);
				if (url.searchParams.get('list') !== 'sorted') return route.fulfill({ json: body });
				const about = Array.from({ length: 9 }, (_, index) => ({ task_id: `t${index}`, title: `Community events venue booking and holiday closure checks, part ${index + 1}`, step_id: null, step_title: null }));
				const items = [{ ...body.items[0], about }, ...body.items.slice(1)];
				return route.fulfill({ json: { ...body, items: came ? [{ ...body.items[1], subject_key: 'came-meanwhile' }, ...items] : items } });
			});
			await openList(page, 'sorted');
			await settle(page);
			const names = (row: Locator) => row.locator('.name').count();
			const unfolded = listItems(page, 'sorted').filter({ hasText: 'part 1' });
			await unfolded.getByRole('button', { name: /^Show all/ }).click();
			await settle(page);
			const all = await names(unfolded);
			const opener = section(page).locator(`button[data-opener="${await link(page, 2).getAttribute('data-opener')}"]`);
			for (const more of [false, true]) {
				await opener.evaluate((el) => el.scrollIntoView({ block: 'center' }));
				await settle(page);
				const at = await top(opener);
				await opener.click();
				await expect(scroller(page)).toHaveCount(0);
				came = more;
				await openSidebarLink(page);
				await expect(listItems(page, 'sorted').first()).toBeVisible();
				if (more) await expect(countButton(page, 'sorted')).toHaveText(`${countsBody('ideal').sorted_points + 1} points`);
				await page.waitForTimeout(1200);
				await holdsFocus(page, opener, 'back');
				expect(await names(unfolded), 'the names folded again').toBe(all);
				expect(Math.abs((await top(opener)) - at), 'the pressed row moved').toBeLessThanOrEqual(1);
				await shot(page, more ? 'back-with-one-more' : 'back-unfolded');
				seen.push(`back${more ? ', with a new correction above it' : ''}: the pressed row at the same height (${at}) with the focus, all ${all} names still shown`);
			}
		});
		for (const [now, what] of [['gone', 'its row left'], ['folded', 'new corrections moved it behind "Show all"'], ['empty', 'its list left']] as const) await step(`5f. Coming back when the pressed row is not drawn any more: ${what}`, 'ideal', async (page, seen) => {
			const id = now === 'empty' ? 'set_aside' : 'sorted';
			let left = false;
			let pressedKey = '';
			await page.route('**/corrected-mistakes**', async (route) => {
				const url = new URL(route.request().url());
				if (url.pathname.endsWith('/trend')) return route.fallback();
				const counts = countsBody('ideal');
				const more = now === 'folded' ? 2 : -1;
				if (!url.pathname.endsWith('/list')) return route.fulfill({ json: withGroups('ideal', !left ? counts : now === 'empty' ? { ...counts, set_aside: 0 } : { ...counts, sorted_points: counts.sorted_points + more, sorted_corrections: counts.sorted_corrections + more }) });
				const body = listBody('ideal', seeded, url);
				if (!left || url.searchParams.get('list') !== id) return route.fulfill({ json: body });
				if (now === 'empty') return route.fulfill({ json: { items: [], next_offset: null } });
				if (now === 'gone') return route.fulfill({ json: { ...body, items: body.items.filter((item) => `sorted:${item.subject_key}#${item.point}` !== pressedKey) } });
				return route.fulfill({ json: { ...body, items: [...[1, 2].map((index) => ({ ...body.items[1], subject_key: `came-meanwhile-${index}` })), ...body.items] } });
			});
			await openList(page, id);
			await settle(page);
			const drawn = await listItems(page, id).count();
			const pressed = madeLink(listItems(page, id).nth(now === 'gone' ? 2 : drawn - 1));
			pressedKey = (await pressed.getAttribute('data-opener'))!;
			await pressed.evaluate((el) => el.scrollIntoView({ block: 'center' }));
			await settle(page);
			const sectionTop = await top(section(page));
			await pressed.click();
			await expect(scroller(page)).toHaveCount(0);
			left = true;
			await openSidebarLink(page);
			await expect(section(page).locator(`button[data-opener="${pressedKey}"]`)).toHaveCount(0, { timeout: 20_000 });
			await page.waitForTimeout(1200);
			await holdsFocus(page, now === 'empty' ? section(page).locator('#corrected-title') : countButton(page, 'sorted'), 'back');
			expect(Math.abs((await top(section(page))) - sectionTop), 'the section moved').toBeLessThanOrEqual(1);
			await shot(page, `back-row-${now}`);
			seen.push(`the focus went to ${now === 'empty' ? 'the heading' : 'the count'}, and the section kept its place (${sectionTop})`);
		});
		await step('6b. A chat that was deleted: its row leaves with its count', 'ideal', async (page, seen) => {
			await openList(page, 'sorted');
			const before = await listItems(page, 'sorted').count();
			const leaving = await listItems(page, 'sorted').nth(2).innerText();
			const at = await top(countButton(page, 'sorted'));
			await page.route('**/api/delegation/threads/*/status*', (route) => route.fulfill({ status: 404, json: { detail: 'gone' } }));
			// From the press on, the server lists neither it nor its count.
			await page.route('**/corrected-mistakes**', async (route) => {
				const url = new URL(route.request().url());
				if (url.pathname.endsWith('/trend')) return route.fallback();
				if (!url.pathname.endsWith('/list')) return route.fulfill({ json: withGroups('ideal', { ...countsBody('ideal'), sorted_points: before - 1, sorted_corrections: 4 }) });
				const body = listBody('ideal', seeded, url);
				return route.fulfill({ json: url.searchParams.get('list') === 'sorted' ? { ...body, items: body.items.filter((item) => item.subject_key !== 'sources') } : body });
			});
			await link(page, 2).click();
			await expect(page.locator('.toast')).toContainText('That chat was deleted, so its corrections are no longer listed.', { timeout: 20_000 });
			await expect(listItems(page, 'sorted')).toHaveCount(before - 1);
			expect(await listItems(page, 'sorted').allInnerTexts()).not.toContain(leaving);
			await expect(countButton(page, 'sorted')).toHaveText(`${before - 1} points`);
			await expect(section(page).getByRole('alert')).toHaveCount(0);
			await holdsFocus(page, countButton(page, 'sorted'), 'after the row left');
			expect(await top(countButton(page, 'sorted')), 'the count moved').toBe(at);
			await shot(page, 'deleted');
			seen.push(`the row left, ${before} points became ${before - 1}, the notice said why, the count kept its place and took the focus`);
		});
		await step('6c. A chat that was deleted while the server still lists it', 'ideal', async (page, seen) => {
			await openList(page, 'sorted');
			await page.route('**/api/delegation/threads/*/status*', (route) => route.fulfill({ status: 404, json: { detail: 'gone' } }));
			await link(page, 1).click();
			await expect(listItems(page, 'sorted').nth(1).getByRole('alert')).toHaveText('That chat was deleted. Its corrections leave this list when it next loads.');
			await holdsFocus(page, link(page, 1), 'after the row stayed');
			await shot(page, 'still-listed');
			seen.push('the row stayed and said what happens next');
		});
		await step('6d. A chat that was deleted takes the only row of its list: the list leaves and the heading takes the focus', 'ideal', async (page, seen) => {
			await openList(page, 'sorted');
			await openList(page, 'set_aside');
			await settle(page);
			await expect(listItems(page, 'set_aside')).toHaveCount(1);
			await page.route('**/api/delegation/threads/*/status*', (route) => route.fulfill({ status: 404, json: { detail: 'gone' } }));
			await page.route('**/corrected-mistakes**', async (route) => {
				const url = new URL(route.request().url());
				if (url.pathname.endsWith('/trend')) return route.fallback();
				if (!url.pathname.endsWith('/list')) return route.fulfill({ json: withGroups('ideal', { ...countsBody('ideal'), set_aside: 0 }) });
				return route.fulfill({ json: url.searchParams.get('list') === 'set_aside' ? { items: [], next_offset: null } : listBody('ideal', seeded, url) });
			});
			await madeLink(listItems(page, 'set_aside').first()).click();
			await expect(page.locator('.toast')).toContainText('That chat was deleted, so its corrections are no longer listed.', { timeout: 20_000 });
			await expect(countButton(page, 'set_aside')).toHaveCount(0);
			await holdsFocus(page, section(page).locator('#corrected-title'), 'after the list left');
			await expect(countButton(page, 'sorted')).toHaveAttribute('aria-expanded', 'true');
			await shot(page, 'deleted-only-row');
			seen.push('the row left with its line, the other list stayed open, and the heading took the focus');
		});
		await step('7. Nothing pops: heights over time as a list opens and closes, a row says why it failed, and the mark leaves', 'ideal', async (page, seen) => {
			// A busy computer can draw no frame for as long as a move takes (180 ms), so one jump proves nothing: a move is done up
			// to five times, and one that really pops never shows a height between.
			const over = (press: () => Promise<void>) => heightsOver(page, '[data-list="sorted"]', press);
			const press = () => over(() => countButton(page, 'sorted').click());
			const moves: Record<string, number[][]> = { 'list opening': [], 'list closing': [], 'error line arriving': [] };
			const shown = (what: string) => moves[what].some((heights) => heights.length > 2);
			await page.route('**/api/delegation/threads/*/status*', (route) => route.abort());
			for (let turn = 0; turn < 5 && !Object.keys(moves).every(shown); turn++) {
				moves['list opening'].push(await press());
				moves['error line arriving'].push(await over(() => link(page, 1).click()));
				await expect(listItems(page, 'sorted').nth(1).getByRole('alert')).toBeVisible();
				moves['list closing'].push(await press());
			}
			await page.unroute('**/api/delegation/threads/*/status*');
			for (const [what, turns] of Object.entries(moves)) seen.push(`${what}, heights drawn: ${turns.map((heights) => heights.join(', ')).join(' / again: ')}`);
			for (const what of Object.keys(moves)) expect(shown(what), `${what} was drawn in one jump every time`).toBe(true);
		});
		await step('11a. After coming back, a scroll with no press or wheel stays where it was put', 'ideal', async (page, seen) => {
			await openList(page, 'waiting');
			await openList(page, 'sorted');
			await settle(page);
			await openAndReturn(page, 'sorted', 2);
			await holdsFocus(page, link(page, 2), 'back');
			await settle(page);
			const change = () => page.evaluate(async () => {
				document.querySelector('.measurement-page')!.append(document.createComment('a change on the page'));
				await new Promise<void>((done) => requestAnimationFrame(() => requestAnimationFrame(() => done())));
			});
			const back = await top(link(page, 2));
			await change();
			expect(await top(link(page, 2)), 'a change on the page moved the pressed row').toBe(back);
			// A scroll that comes with no wheel, touch, press or key, as from find in page or a screen reader.
			await scroller(page).evaluate((box) => { box.scrollTop -= 120; });
			await settle(page);
			const put = await top(link(page, 2));
			expect(put - back, 'the page did not scroll').toBe(120);
			await change();
			const after = await top(link(page, 2));
			seen.push(`the pressed row was at ${back}, the scroll put it at ${put}, and the next change on the page left it at ${after}`);
			expect(after, 'the scroll was undone').toBe(put);
		});
		for (const [part, which, reduced] of [['b', 0, false], ['c', 0, true], ['d', 4, false], ['e', 4, true]] as const) await step(`11${part}. A deleted chat’s row closes as the next one opens, so the list never grows and shrinks back: ${which ? 'the last row shown' : 'the first row'}${reduced ? ', with reduced motion' : ''}`, 'many', async (page, seen) => {
			await settle(page);
			const gone = listBody('many', seeded, new URL('http://x/corrected-mistakes/list?list=sorted&offset=0&limit=6')).items[which];
			const before = await listItems(page, 'sorted').allInnerTexts();
			await page.route('**/api/delegation/threads/*/status*', (route) => route.fulfill({ status: 404, json: { detail: 'gone' } }));
			await page.route('**/corrected-mistakes**', async (route) => {
				const url = new URL(route.request().url());
				if (url.pathname.endsWith('/trend')) return route.fallback();
				if (!url.pathname.endsWith('/list')) return route.fulfill({ json: withGroups('many', { ...countsBody('many'), sorted_points: 999 }) });
				const limit = Number(url.searchParams.get('limit'));
				url.searchParams.set('limit', String(limit + 1));
				const body = listBody('many', seeded, url);
				return route.fulfill({ json: { ...body, items: body.items.filter((item) => item.subject_key !== gone.subject_key || item.point !== gone.point).slice(0, limit) } });
			});
			const heights = await heightsOver(page, '[data-list="sorted"]', async () => {
				await link(page, which).click();
				await expect(page.locator('.toast')).toContainText('That chat was deleted, so its corrections are no longer listed.', { timeout: 20_000 });
			});
			await expect(listItems(page, 'sorted')).toHaveCount(before.length);
			expect((await listItems(page, 'sorted').allInnerTexts()).slice(0, -1), 'the rows left are not the ones there were without the deleted one').toEqual(before.filter((_, index) => index !== which));
			const ends = [heights[0], heights[heights.length - 1]];
			seen.push(`${before.length} rows before and after; heights drawn: ${heights.join(', ')}`);
			expect(Math.max(...heights) - Math.max(...ends), 'the list grew taller than it started and ended').toBeLessThanOrEqual(2);
			expect(Math.min(...ends) - Math.min(...heights), 'the list shrank below where it started and ended').toBeLessThanOrEqual(2);
		}, reduced);
		await step('11f. A correction that arrives above as a deleted chat’s row leaves does not move the rows being read', 'many', async (page, seen) => {
			// Chromium keeps the reading place by itself; the desktop app's engine does not.
			await page.addStyleTag({ content: '.measurement-scroller, .measurement-scroller * { overflow-anchor: none !important }' });
			const twelve = listBody('many', seeded, new URL('http://x/corrected-mistakes/list?list=sorted&offset=0&limit=12')).items;
			let served = twelve;
			await page.route('**/corrected-mistakes**', (route) => {
				const url = new URL(route.request().url());
				if (url.pathname.endsWith('/trend')) return route.fallback();
				if (!url.pathname.endsWith('/list')) return route.fulfill({ json: withGroups('many', { ...countsBody('many'), sorted_points: served.length }) });
				const from = Number(url.searchParams.get('offset')), to = from + Number(url.searchParams.get('limit'));
				return route.fulfill({ json: { items: served.slice(from, to), next_offset: to < served.length ? to : null } });
			});
			await showAll(page, 'sorted');
			await expect(listItems(page, 'sorted')).toHaveCount(12);
			await settle(page);
			await listItems(page, 'sorted').nth(3).evaluate((el) => { const box = el.closest('.measurement-scroller')!; box.scrollTop += el.getBoundingClientRect().top - box.getBoundingClientRect().top - 10; });
			await settle(page);
			await page.route('**/api/delegation/threads/*/status*', (route) => route.fulfill({ status: 404, json: { detail: 'gone' } }));
			served = [{ ...twelve[0], subject_key: 'arrived' }, ...twelve.filter((_, index) => index !== 5)];
			// The row being read, found again by its own name: its place in the list changes.
			const places = await follow(page, (await link(page, 3).getAttribute('data-opener'))!);
			await link(page, 5).click();
			await expect(page.locator('.toast')).toContainText('That chat was deleted, so its corrections are no longer listed.', { timeout: 20_000 });
			await page.waitForTimeout(700);
			await expect(listItems(page, 'sorted')).toHaveCount(12);
			await expect(section(page).locator('[data-opener^="sorted:arrived#"]'), 'the new correction is not in the list').toHaveCount(1);
			const tops = await places();
			seen.push(`where the row being read was drawn: ${tops.join(', ')}`);
			expect(Math.max(...tops) - Math.min(...tops), 'the row being read moved').toBeLessThanOrEqual(1);
		});
		await step('11g. A correction that arrives at the end of an open list does not move the rows being read in the next list, as a deleted chat’s row leaves there', 'many', async (page, seen) => {
			await page.addStyleTag({ content: '.measurement-scroller, .measurement-scroller * { overflow-anchor: none !important }' });
			const first = (list: string, limit: number) => listBody('many', seeded, new URL(`http://x/corrected-mistakes/list?list=${list}&offset=0&limit=${limit}`)).items;
			const served: Record<string, ReturnType<typeof first>> = { waiting: [], sorted: first('sorted', 8), set_aside: first('set_aside', 12) };
			await page.route('**/corrected-mistakes**', (route) => {
				const url = new URL(route.request().url());
				if (url.pathname.endsWith('/trend')) return route.fallback();
				if (!url.pathname.endsWith('/list')) return route.fulfill({ json: withGroups('many', { ...countsBody('many'), sorted_points: served.sorted.length, set_aside: served.set_aside.length }) });
				const from = Number(url.searchParams.get('offset')), to = from + Number(url.searchParams.get('limit')), all = served[url.searchParams.get('list')!];
				return route.fulfill({ json: { items: all.slice(from, to), next_offset: to < all.length ? to : null } });
			});
			await showAll(page, 'sorted');
			await expect(listItems(page, 'sorted')).toHaveCount(8);
			await openList(page, 'set_aside');
			await settle(page);
			await listItems(page, 'set_aside').nth(1).evaluate((el) => { const box = el.closest('.measurement-scroller')!; box.scrollTop += el.getBoundingClientRect().top - box.getBoundingClientRect().top - 10; });
			await settle(page);
			await page.route('**/api/delegation/threads/*/status*', (route) => route.fulfill({ status: 404, json: { detail: 'gone' } }));
			served.sorted = [...served.sorted, { ...served.sorted[0], subject_key: 'arrived' }];
			served.set_aside = served.set_aside.filter((_, index) => index !== 2);
			const places = await follow(page, (await madeLink(listItems(page, 'set_aside').nth(1)).getAttribute('data-opener'))!);
			await madeLink(listItems(page, 'set_aside').nth(2)).click();
			await expect(page.locator('.toast')).toContainText('That chat was deleted, so its corrections are no longer listed.', { timeout: 20_000 });
			await page.waitForTimeout(700);
			await expect(listItems(page, 'sorted'), 'the new correction is not in the list above').toHaveCount(9);
			const tops = await places();
			seen.push(`where the row being read was drawn: ${tops.join(', ')}`);
			expect(Math.max(...tops) - Math.min(...tops), 'the row being read moved').toBeLessThanOrEqual(1);
		});
		for (const [part, reduced] of [['h', false], ['i', true]] as const) await step(`11${part}. The waiting line leaves as a deleted chat’s row does, and the rows being read do not move${reduced ? ', with reduced motion' : ''}`, 'many', async (page, seen) => {
			await page.addStyleTag({ content: '.measurement-scroller, .measurement-scroller * { overflow-anchor: none !important }' });
			const twelve = listBody('many', seeded, new URL('http://x/corrected-mistakes/list?list=sorted&offset=0&limit=12')).items;
			let served = twelve, waiting = countsBody('many').waiting;
			await page.route('**/corrected-mistakes**', (route) => {
				const url = new URL(route.request().url());
				if (url.pathname.endsWith('/trend')) return route.fallback();
				if (!url.pathname.endsWith('/list')) return route.fulfill({ json: withGroups('many', { ...countsBody('many'), waiting, sorted_points: served.length }) });
				const from = Number(url.searchParams.get('offset')), to = from + Number(url.searchParams.get('limit'));
				return route.fulfill({ json: { items: served.slice(from, to), next_offset: to < served.length ? to : null } });
			});
			await showAll(page, 'sorted');
			await expect(listItems(page, 'sorted')).toHaveCount(12);
			await expect(countButton(page, 'waiting'), 'nothing is waiting to begin with').toHaveCount(1);
			await settle(page);
			await listItems(page, 'sorted').nth(1).evaluate((el) => { const box = el.closest('.measurement-scroller')!; box.scrollTop += el.getBoundingClientRect().top - box.getBoundingClientRect().top - 10; });
			await settle(page);
			await page.route('**/api/delegation/threads/*/status*', (route) => route.fulfill({ status: 404, json: { detail: 'gone' } }));
			served = twelve.filter((_, index) => index !== 2); waiting = 0;
			const places = await follow(page, (await link(page, 1).getAttribute('data-opener'))!);
			await link(page, 2).click();
			await expect(page.locator('.toast')).toContainText('That chat was deleted, so its corrections are no longer listed.', { timeout: 20_000 });
			await page.waitForTimeout(700);
			await expect(listItems(page, 'sorted')).toHaveCount(11);
			await expect(countButton(page, 'waiting'), 'the waiting line is still there').toHaveCount(0);
			await holdsFocus(page, countButton(page, 'sorted'), 'after the row left');
			const tops = await places();
			seen.push(`where the row being read was drawn: ${tops.join(', ')}`);
			expect(Math.max(...tops) - Math.min(...tops), 'the row being read moved').toBeLessThanOrEqual(1);
		}, reduced);
		for (const [part, reduced] of [['j', false], ['k', true]] as const) await step(`11${part}. The waiting line and the pressed row’s own list leave together, and the rows being read above it do not move${reduced ? ', with reduced motion' : ''}`, 'ideal', async (page, seen) => {
			await page.addStyleTag({ content: '.measurement-scroller, .measurement-scroller * { overflow-anchor: none !important }' });
			await openList(page, 'sorted');
			await openList(page, 'set_aside');
			await expect(listItems(page, 'set_aside')).toHaveCount(1);
			await expect(countButton(page, 'waiting'), 'nothing is waiting to begin with').toHaveCount(1);
			const pressed = madeLink(listItems(page, 'set_aside').first());
			await pressed.evaluate((el) => el.scrollIntoView({ block: 'center' }));
			await settle(page);
			await page.route('**/api/delegation/threads/*/status*', (route) => route.fulfill({ status: 404, json: { detail: 'gone' } }));
			await page.route('**/corrected-mistakes**', (route) => {
				const url = new URL(route.request().url());
				if (url.pathname.endsWith('/trend')) return route.fallback();
				if (!url.pathname.endsWith('/list')) return route.fulfill({ json: withGroups('ideal', { ...countsBody('ideal'), waiting: 0, set_aside: 0 }) });
				return route.fulfill({ json: url.searchParams.get('list') === 'sorted' ? listBody('ideal', seeded, url) : { items: [], next_offset: null } });
			});
			const places = await follow(page, (await link(page, await listItems(page, 'sorted').count() - 1).getAttribute('data-opener'))!);
			await pressed.click();
			await expect(page.locator('.toast')).toContainText('That chat was deleted, so its corrections are no longer listed.', { timeout: 20_000 });
			await page.waitForTimeout(700);
			for (const id of ['waiting', 'set_aside'] as const) await expect(countButton(page, id), `the ${id} line is still there`).toHaveCount(0);
			await holdsFocus(page, section(page).locator('#corrected-title'), 'after the lists left');
			const tops = await places();
			seen.push(`where the row being read was drawn: ${tops.join(', ')}`);
			expect(Math.max(...tops) - Math.min(...tops), 'the row being read moved').toBeLessThanOrEqual(1);
		}, reduced);
		for (const state of ['ideal', 'long']) await step(`8. The tap areas of neighbouring rows do not overlap: ${state}`, state, async (page, seen) => {
			for (const id of ['waiting', 'sorted', 'set_aside'] as const) if (await countButton(page, id).and(page.locator('[aria-expanded="false"]')).count()) await openList(page, id);
			await settle(page);
			const more = section(page).locator('dd').getByRole('button', { name: /^Show all/ });
			while (await more.count()) await more.first().click();
			// The names slide open after the press; measured on the way, they are closer together than they end up.
			await page.waitForTimeout(400);
			await settle(page);
			// A finger gets a whole tap area on every link. With a mouse, links on lines one below the other keep to their line.
			const { finger, small, gaps } = await section(page).evaluate((el) => {
				const areas = [...el.querySelectorAll<HTMLElement>('button.link')].map((button) => {
					const box = button.getBoundingClientRect();
					const drawn = getComputedStyle(button, '::after');
					const wide = parseFloat(drawn.width); const high = Math.max(parseFloat(drawn.height), box.height);
					const middle = box.top + box.height / 2; const across = box.left + box.width / 2;
					return { top: middle - high / 2, bottom: middle + high / 2, left: across - wide / 2, right: across + wide / 2, name: button.textContent!.trim() };
				}).sort((a, b) => a.top - b.top);
				return {
					finger: matchMedia('(pointer: coarse)').matches,
					small: areas.filter((area) => area.bottom - area.top < 43.5 || area.right - area.left < 43.5).map((area) => `${area.name}: ${(area.bottom - area.top).toFixed(1)} px`),
					gaps: areas.flatMap((area, index) => areas.slice(index + 1).filter((next) => next.top < area.bottom - 0.5 && next.left < area.right && next.right > area.left).map((next) => `${area.name} / ${next.name}: ${(area.bottom - next.top).toFixed(1)} px`)),
				};
			});
			expect(finger, 'a phone is pressed with a finger').toBe(narrow(page));
			seen.push(gaps.length ? `overlaps: ${gaps.join('; ')}` : 'no two tap areas overlap, with every list and every name open');
			if (finger) expect(small, 'a tap area is smaller than a finger needs').toEqual([]);
			else seen.push(`with a mouse, ${small.length} links are as tall as their line`);
			expect(gaps).toEqual([]);
		});
		/** Rows made for one step, around the finished work and the file that are really there. */
		const serveRow = (page: Page, about: object[], file: string | null, outside = false, agent = seeded.writerThreadId) => page.route('**/corrected-mistakes/list**', (route) => route.fulfill({ json: { next_offset: null, items: [{
			subject_key: 'made', point: 1, points: 1, made_at: '2026-12-15T17:20:00+00:00', agent_id: agent, agent_name: 'Correspondence agent', private: false,
			source: { kind: 'message', thread_id: agent, message_id: seeded.said[seeded.writerThreadId].id, seq: seeded.said[seeded.writerThreadId].seq },
			went_wrong: 'I opened with the name on the account.', about, instruction_file: file ? { path: file, name: path.basename(file), private: false, outside_project: outside } : null, outcome: 'fixed',
		}] } }));
		const named = (title: string, target: object | null) => ({ task_id: title, title, step_id: null, step_title: null, private: false, plan_target: target });
		const planRow = (page: Page, node: string | null) => page.locator(`[id="plan-row-${node}"]`);
		/** Presses a name, checks where it went, then comes back by the buttons a person has. */
		const goAndReturn = async (page: Page, name: string, arrived: () => Promise<void>, leave: () => Promise<void>, by: 'click' | 'key' = 'click') => {
			const opener = section(page).locator(`button[data-opener="${await nameLink(page, name).getAttribute('data-opener')}"]`);
			await opener.evaluate((el) => el.scrollIntoView({ block: 'center' }));
			await settle(page);
			const at = await top(opener);
			if (by === 'click') await opener.click();
			else { await opener.focus(); await page.keyboard.press('Enter'); }
			await expect(scroller(page)).toHaveCount(0, { timeout: 20_000 });
			await arrived();
			await leave();
			await openSidebarLink(page);
			await expect(opener).toBeVisible({ timeout: 20_000 });
			await page.waitForTimeout(1200);
			await holdsFocus(page, opener, 'back');
			expect(Math.abs((await top(opener)) - at), 'the pressed link moved').toBeLessThanOrEqual(1);
		};
		const leavePlan = async (page: Page) => { if (narrow(page)) await page.keyboard.press('Escape'); };
		for (const [id, name, key, what] of [
			['9a', 'Q3 supplier letter', 'Q3 supplier letter', 'a finished task'],
			['9b', 'Q3 reminder letter (Draft)', 'Q3 reminder letter/Draft', 'a step of a finished run'],
			['9c', 'Delivery times research, under “Check the sources”', 'Delivery times research', 'a subagent’s finished task'],
		] as const) await step(`${id}. The name of ${what} opens it in its plan, and coming back keeps the place`, 'ideal', async (page, seen) => {
			const target = seeded.tasks[key];
			await openList(page, 'sorted');
			await settle(page);
			await goAndReturn(page, name, async () => {
				await expect(planRow(page, target.node_id).or(planRow(page, target.step_id)).first()).toBeInViewport({ timeout: 20_000 });
				await page.waitForTimeout(800);
				const focused = await page.evaluate(() => document.activeElement?.closest('.tree-row')?.id ?? null);
				await shot(page, `plan-${id}`);
				seen.push(`the plan opened with the focus on ${focused === `plan-row-${target.node_id}` ? 'its row' : focused === `plan-row-${target.step_id}` ? 'the step it was done under' : focused}`);
				expect([`plan-row-${target.node_id}`, `plan-row-${target.step_id}`]).toContain(focused);
			}, () => leavePlan(page), id === '9b' ? 'key' : 'click');
			seen.push('back: the pressed name at the same height with the focus');
		});
		await step('9d. The name of the instruction file opens the file, and coming back keeps the place', 'ideal', async (page, seen) => {
			await openList(page, 'sorted');
			await settle(page);
			await goAndReturn(page, path.basename(seeded.standard), async () => {
				await expect(page.getByText('Use the name the person signs with.').first()).toBeVisible({ timeout: 20_000 });
				await page.waitForTimeout(1000);
				await shot(page, 'instruction-file');
			}, async () => { if (narrow(page)) await leaveDocument(page); });
			seen.push('the file opened beside the chat of the agent that wrote in it; back: the pressed name at the same height with the focus');
		});
		await step('9e. A name brought in by "Show all" is there, with the others, on the way back', 'ideal', async (page, seen) => {
			const letter = seeded.tasks['Q3 supplier letter'];
			await serveRow(page, Array.from({ length: 9 }, (_, index) => named(`Supplier letter, part ${index + 1}`, letter)), null);
			await openList(page, 'sorted');
			await listItems(page, 'sorted').first().getByRole('button', { name: 'Show all 9' }).click();
			await settle(page);
			await goAndReturn(page, 'part 8', () => expect(planRow(page, letter.node_id)).toBeInViewport({ timeout: 20_000 }), () => leavePlan(page));
			await expect(section(page).locator('.name').filter({ hasText: 'part' })).toHaveCount(9);
			seen.push('all nine names still shown, the eighth with the focus at the same height');
		});
		await step('9f. A task that was deleted since the list was read: its plan opens and says so', 'ideal', async (page, seen) => {
			await serveRow(page, [named('Old letter', { thread_id: seeded.writerThreadId, node_id: 'not-there', step_id: null })], null);
			await openList(page, 'sorted');
			await nameLink(page, 'Old letter').click();
			await expect(page.getByText('That task isn’t in this plan.')).toBeVisible({ timeout: 20_000 });
			await page.waitForTimeout(800);
			await shot(page, 'plan-without-it');
			seen.push('the plan said the task is not in it');
		});
		const subagentsFile = async (page: Page, seen: string[], name: string) => {
			await serveRow(page, [], seeded.standard, false, seeded.subagentThreadId);
			await openList(page, 'sorted');
			await settle(page);
			await goAndReturn(page, path.basename(seeded.standard), async () => {
				await expect(page.getByText('Use the name the person signs with.').first()).toBeVisible({ timeout: 20_000 });
				await page.waitForTimeout(1000);
				await shot(page, name);
			}, async () => { if (narrow(page)) await leaveDocument(page); });
			seen.push('the file was on screen beside the parent’s chat; back: the pressed name at the same height with the focus');
		};
		await step('9g. The instruction file a subagent wrote in opens beside its parent’s chat, and coming back keeps the place', 'ideal', (page, seen) => subagentsFile(page, seen, 'instruction-file-subagent'));
		await step('10. A name that cannot be opened says why beside itself, and the list stays', 'ideal', async (page, seen) => {
			const status = '**/api/delegation/threads/*/status*';
			for (const [name, file, answer, says] of [
				['Letter', null, { status: 404, json: { detail: 'gone' } }, 'The chat that task was in was deleted. Its link leaves this list when it next loads.'],
				['Letter', null, { status: 500, json: FAILURE }, `Couldn’t open it. Try again.Reference: ${FAILURE.reference}`],
				// The server's own answer for a file that is not there.
				['not-there.md', path.join(path.dirname(seeded.standard), 'not-there.md'), null, 'That file was moved or deleted. Ask this agent where it is.'],
			] as const) {
				await page.unroute('**/corrected-mistakes/list**');
				await serveRow(page, [named('Letter', seeded.tasks['Q3 supplier letter'])], file);
				if (await countButton(page, 'sorted').getAttribute('aria-expanded') === 'true') await countButton(page, 'sorted').click();
				await expect(listItems(page, 'sorted')).toHaveCount(0);
				await openList(page, 'sorted');
				await expect(nameLink(page, name)).toBeVisible({ timeout: 20_000 });
				await settle(page);
				if (answer) await page.route(status, (route) => route.fulfill(answer));
				await nameLink(page, name).click();
				const line = section(page).locator('.name').filter({ hasText: name }).first();
				await expect(line.getByRole('alert')).toBeVisible({ timeout: 20_000 });
				await settle(page);
				expect((await line.innerText()).replace(/\n+/g, '')).toContain(says);
				await holdsFocus(page, nameLink(page, name), 'after a failed open');
				await expect(section(page).getByRole('alert')).toHaveCount(1);
				await shot(page, `name-failed-${answer ? answer.status : path.basename(name, '.md')}`);
				if (answer) await page.unroute(status);
				seen.push(`"${says}" under "${name}", the focus on it`);
			}
		});
		await step('10b. A file this agent’s chat may not show is no link, and its line says why', 'ideal', async (page, seen) => {
			await serveRow(page, [named('Letter', seeded.tasks['Q3 supplier letter'])], seeded.outside, true);
			await openList(page, 'sorted');
			const line = section(page).locator('.name').filter({ hasText: path.basename(seeded.outside) });
			await expect(line).toHaveText(`${seeded.outside}, which this agent’s chat can’t open`);
			await expect(line.getByRole('button')).toHaveCount(0);
			await settle(page);
			await shot(page, 'file-outside');
			seen.push(`"${await line.innerText()}", with nothing to press`);
		});
		await step('6a. A chat that cannot be reached', 'ideal', async (page, seen) => {
			const says = 'Couldn’t open it. Try again.';
			await openList(page, 'sorted');
			await page.route('**/api/delegation/threads/*/status*', (route) => route.fulfill({ status: 500, json: FAILURE }));
			await link(page, 1).click();
			await expect(listItems(page, 'sorted').nth(1).getByRole('alert')).toHaveText(says);
			await expect(listItems(page, 'sorted').nth(1)).toContainText(`Reference: ${FAILURE.reference}`);
			await holdsFocus(page, link(page, 1), 'after a failed open');
			await shot(page, 'unreachable');
			await page.unroute('**/api/delegation/threads/*/status*');
			await link(page, 1).click();
			await expect(scroller(page)).toHaveCount(0);
			seen.push(`"${says}" on its own row, with the focus; pressed again once reachable, it opened`);
		});
		// Last, because the project it adds stays in the sidebar.
		await step('9h. It opens there too when the subagent is in another project than its parent', 'ideal', async (page, seen) => {
			await leaveSubagentBehind(page.request, seeded);
			await subagentsFile(page, seen, 'instruction-file-subagent-elsewhere');
		});
		expect(failed, failed.join(' | ')).toEqual([]);
	});
}
