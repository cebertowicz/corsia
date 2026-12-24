import fs from 'node:fs';
import path from 'node:path';
import type { Browser, Locator, Page } from '@playwright/test';
import { test, expect } from '../support/test';
import { COMMENT, countButton, CORRECTING, listItems, openList, openSidebarLink, section, seedScope, showAll } from '../support/corrected-mistakes-fixture';
import { openState, states } from './corrected-mistakes';

// Frames of every state of "Mistakes you corrected" at the widths it is reviewed at, then a press walk. Run through
// scripts/e2e-local with CORRECTED_OUT set to the directory the frames and the walk's report go in.
const OUT = process.env.CORRECTED_OUT ?? '';
const PARTS = (process.env.CORRECTED_PARTS ?? 'frames,walk').split(',');
test.use({ seedPerTest: true });
test.skip(!OUT, 'Runs only when an output directory is named.');

const SIZES = [{ width: 1440, height: 900 }, { width: 393, height: 852 }];
/** Tall enough that the whole section is drawn at once, so its frame is not cut by the page's scroller. */
const TALL: Record<number, number> = { 1440: 3200, 393: 5200 };
/** Seen again among the sections around it, in the window a person has. */
const AMONG = ['ideal', 'sorted', 'loading', 'error-long', 'empty', 'kinds', 'returned'];

async function newPage(browser: Browser, size: { width: number; height: number }, colorScheme: 'light' | 'dark', reducedMotion: 'reduce' | 'no-preference' = 'no-preference') {
	const context = await browser.newContext({ viewport: size, baseURL: test.info().project.use.baseURL, hasTouch: true, colorScheme, reducedMotion, locale: 'en-US', timezoneId: 'America/Los_Angeles' });
	const page = await context.newPage();
	return { page, done: () => context.close() };
}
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
			const { page, done } = await newPage(browser, size, scheme);
			const name = `${state}-${size.width}-${scheme}`;
			try {
				const among = AMONG.includes(state);
				await openState(page, seeded, state, among);
				if (among) {
					if (state !== 'returned') await toSection(page);
					await settle(page);
					await page.screenshot({ path: path.join(OUT, `page-${name}.png`) });
				}
				await page.setViewportSize({ width: size.width, height: TALL[size.width] });
				await settle(page);
				const wide = await tooWide(page);
				if (wide.length) failed.push(`${name}: wider than its box: ${wide.join(', ')}`);
				await section(page).screenshot({ path: path.join(OUT, `${name}.png`) });
			} catch (error) {
				failed.push(`${name}: ${String((error as Error).message ?? error).split('\n')[0]}`);
			} finally { await done(); }
		}
		fs.writeFileSync(path.join(OUT, `frames-${size.width}-${scheme}.txt`), failed.length ? failed.join('\n') : `all ${states.length} states drawn`);
		expect(failed, failed.join(' | ')).toEqual([]);
	});
}

if (PARTS.includes('walk')) for (const size of SIZES) {
	test(`walk ${size.width}`, async ({ browser, request }) => {
		test.setTimeout(900_000);
		const seeded = await seedScope(request);
		fs.mkdirSync(OUT, { recursive: true });
		const shot = (page: Page, name: string) => page.screenshot({ path: path.join(OUT, `walk-${name}-${size.width}.png`) });
		const report: string[] = [];
		const failed: string[] = [];
		const step = async (name: string, state: string, run: (page: Page, seen: string[]) => Promise<void>, reduced = false) => {
			const seen: string[] = [];
			const errors: string[] = [];
			const { page, done } = await newPage(browser, size, 'light', reduced ? 'reduce' : 'no-preference');
			page.on('pageerror', (error) => errors.push(String(error)));
			let problem = '';
			try {
				await openState(page, seeded, state, true);
				await toSection(page);
				await run(page, seen);
			} catch (error) {
				problem = String((error as Error).message ?? error).split('\n').slice(0, 6).join(' / ');
				await shot(page, `failed-${failed.length}`).catch(() => undefined);
			} finally { await done(); }
			if (errors.length) problem = `${problem} PAGE ERROR: ${errors.join(' | ')}`.trim();
			if (problem) failed.push(name);
			report.push([`## ${problem ? 'FAILED' : 'passed'}: ${name}`, ...seen.map((line) => `- ${line}`), ...(problem ? [`- problem: ${problem}`] : [])].join('\n'));
			fs.writeFileSync(path.join(OUT, `walk-${size.width}.md`), `${report.join('\n\n')}\n`);
		};
		const holdsFocus = async (page: Page, target: Locator, what: string) => {
			await page.waitForTimeout(350);
			expect(await target.evaluate((el) => el === document.activeElement), `${what}: focus is elsewhere`).toBe(true);
		};
		const top = async (target: Locator) => Math.round((await target.boundingBox())!.y);
		const link = (page: Page, index: number) => listItems(page, 'sorted').nth(index).locator('button.link');

		await step('1. A count opens and closes by click, tap and key, and does not move', 'ideal', async (page, seen) => {
			const count = countButton(page, 'sorted');
			const at = await top(count);
			for (const by of ['click', 'tap', 'key'] as const) {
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
		await step('5a. A correction made in chat opens at its message, and coming back keeps the place', 'ideal', async (page, seen) => {
			await openList(page, 'waiting');
			await openList(page, 'sorted');
			const opener = listItems(page, 'waiting').first().locator('button.link');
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
		});
		await step('5c. A correction from Local only work opens its chat', 'ideal', async (page, seen) => {
			await openList(page, 'sorted');
			await listItems(page, 'sorted').filter({ hasText: 'Open it to read it.' }).locator('button.link').click();
			await expect(scroller(page)).toHaveCount(0);
			await page.waitForTimeout(1000);
			await expect(page.locator('.chat-message-landed')).toHaveCount(0);
			seen.push('the chat opened, with no message marked');
		});
		await step('5d. A message that is no longer in its chat is said', 'ideal', async (page, seen) => {
			const gone = {
				subject_key: 'gone', point: 1, points: 1, made_at: '2026-12-15T17:20:00+00:00', agent_id: seeded.threadId, agent_name: 'Research agent', private: false,
				source: { kind: 'message', thread_id: seeded.threadId, message_id: 'not-there', seq: 1 }, went_wrong: 'I listed six sources without saying when each was published.', about: [], instruction_file: null, ended: 'fixed',
			};
			await page.route('**/corrected-mistakes/list**', (route) => route.fulfill({ json: { items: [gone], next_offset: null } }));
			await openList(page, 'sorted');
			await link(page, 0).click();
			await expect(page.locator('.toast')).toContainText('Couldn’t find that message in this chat.', { timeout: 20_000 });
			await shot(page, 'missing');
			seen.push('the notice was shown over the chat');
		});
		for (const status of [0, 404]) await step(status ? '6b. A chat that was deleted' : '6a. A chat that cannot be reached', 'ideal', async (page, seen) => {
			const says = status ? 'That chat was deleted.' : 'Couldn’t open it. Try again.';
			await openList(page, 'sorted');
			await page.route('**/api/delegation/threads/*/status*', (route) => (status ? route.fulfill({ status, json: { detail: 'gone' } }) : route.abort()));
			await link(page, 1).click();
			await expect(listItems(page, 'sorted').nth(1).getByRole('alert')).toHaveText(says);
			await holdsFocus(page, link(page, 1), 'after a failed open');
			await shot(page, status ? 'deleted' : 'unreachable');
			await page.unroute('**/api/delegation/threads/*/status*');
			await link(page, 1).click();
			await expect(scroller(page)).toHaveCount(0);
			seen.push(`"${says}" on its own row, with the focus; pressed again once reachable, it opened`);
		});
		expect(failed, failed.join(' | ')).toEqual([]);
	});
}
