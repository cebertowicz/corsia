import { expect, type Locator, type Page } from '@playwright/test';
import { leaveDocument, openSidebarLink, section } from './corrected-mistakes-fixture';

// What the overview's walk presses with, and what it reads back. A press is by click, by tap or by key.

export type By = 'click' | 'tap' | 'key';
/** Where a name under a point is followed from, and what it opens. */
export type From = { key: string; name: string; kind: 'task' | 'document' | 'chat' };

/** A sentence only that name's own file has: the document open before can still be showing when the next one is pressed. */
const IN_THE_FILE: Record<string, string> = {
	'client-letters.md': 'Use the name the person signs with.',
	'Written into a workflow': 'Check the room list and the venue terms before confirming a room',
	'Saved as a lesson': 'Check venue terms before committing a booking.',
};

export const isOpen = (count: Locator, open: boolean) => expect(count).toHaveAttribute('aria-expanded', String(open));
const top = async (target: Locator) => Math.round((await target.boundingBox())!.y);

export async function press(page: Page, target: Locator, by: By) {
	if (by === 'tap') await target.tap();
	else if (by === 'click') await target.click();
	else { await target.focus(); await page.keyboard.press('Enter'); }
}

/** What is open in the section, for a step to record where the design does not say what should be. */
export const whatIsOpen = (page: Page) => section(page).evaluate((el) => {
	const pressed = el.querySelector('.segmented .active')?.textContent?.trim() ?? 'none';
	const open = [...el.querySelectorAll('button.count[aria-expanded="true"]')].map((button) => button.getAttribute('data-opener'));
	const table = el.querySelector('[data-periods]')?.getAttribute('aria-expanded');
	return `breakdown "${pressed}"; open: ${open.join(', ') || 'nothing'}; table by period: ${table === undefined ? 'not offered' : table === 'true' ? 'open' : 'closed'}`;
});

/** Opens and closes each of these counts, by click or tap and then by key. */
export async function everyCount(page: Page, counts: Locator, seen: string[], narrow: boolean) {
	const total = await counts.count();
	expect(total, 'no count to press').toBeGreaterThan(0);
	for (let index = 0; index < total; index++) {
		const count = counts.nth(index);
		for (const by of [narrow ? 'tap' : 'click', 'key'] as const) for (const open of [true, false]) {
			await press(page, count, by);
			await isOpen(count, open);
		}
		seen.push(`${await count.getAttribute('aria-label') ?? await count.textContent()}: opened and closed`);
	}
}

/** Back to Measurement, by the buttons a person has. */
async function back(page: Page, from: From, by: By, narrow: boolean) {
	if (narrow && from.kind === 'task') await page.keyboard.press('Escape');
	if (by !== 'key') {
		if (narrow && from.kind === 'document') await leaveDocument(page);
		await openSidebarLink(page);
		return;
	}
	if (narrow && from.kind === 'document') {
		const comments = page.getByRole('button', { name: 'Close comments', exact: true });
		if (await comments.isVisible()) { await press(page, comments, 'key'); await expect(comments).toHaveCount(0); }
		await press(page, page.locator('button.h-back-phone'), 'key');
	}
	if (narrow) await press(page, page.getByRole('button', { name: /^Toggle sidebar/ }), 'key');
	await press(page, page.getByRole('link', { name: 'Measurement', exact: true }), 'key');
}

/**
 * Follows a name under an open list and comes back. The design asks for the same breakdown, groups, rows and height,
 * with the focus on what was pressed.
 */
export async function thereAndBack(page: Page, seen: string[], from: From, by: By, narrow: boolean) {
	const count = section(page).locator(`button.count[data-opener="${from.key}"]`);
	if (await count.getAttribute('aria-expanded') !== 'true') await press(page, count, by);
	await isOpen(count, true);
	const list = section(page).locator(`[data-list="${from.key}"]`);
	await expect(list.locator('li.point').first()).toBeVisible();
	// A point's own first line says where it was made; every other name is under it.
	const named = list.locator(from.kind === 'chat' ? '.made button.link' : '.name button.link').filter({ hasText: from.name }).first();
	if (!await named.count()) {
		await list.getByRole('button', { name: /^Show all/ }).click();
		await expect(list.getByRole('button', { name: 'Show fewer' })).toBeVisible();
	}
	const opener = section(page).locator(`button[data-opener="${await named.getAttribute('data-opener')}"]`);
	// What is above can still be settling from the last return, so the row is centred until it stays put.
	let at = Number.NaN;
	for (let tries = 0; tries < 20; tries++) {
		await opener.evaluate((el) => el.scrollIntoView({ block: 'center' }));
		await page.waitForTimeout(400);
		const now = await top(opener);
		if (now === at) break;
		at = now;
	}
	const layout = () => page.evaluate(() => {
		const box = document.querySelector<HTMLElement>('.measurement-scroller')!;
		const lists = [...box.querySelectorAll<HTMLElement>('[data-list]')].filter((el) => el.offsetHeight).map((el) => `${el.dataset.list} ${el.offsetHeight}px/${el.querySelectorAll('li.point').length}`);
		return `scrolled ${Math.round(box.scrollTop)} of ${box.scrollHeight - box.clientHeight}; ${lists.join(', ')}`;
	});
	const was = await layout();
	const rows = await list.locator('li.point').count();
	const pressed = await section(page).locator('.segmented .active').textContent();
	await press(page, opener, by);
	await expect(page.locator('.measurement-scroller')).toHaveCount(0, { timeout: 20_000 });
	if (from.kind === 'document') await expect(page.getByText(IN_THE_FILE[from.name]).first()).toBeVisible({ timeout: 20_000 });
	await page.waitForTimeout(800);
	await back(page, from, by, narrow);
	await expect(opener).toBeVisible({ timeout: 20_000 });
	await page.waitForTimeout(1_200);
	await expect(opener, 'the focus is not on what was pressed').toBeFocused();
	await isOpen(count, true);
	await expect(list.locator('li.point')).toHaveCount(rows);
	await expect(section(page).locator('.segmented .active')).toHaveText(pressed!);
	const moved = await top(opener) - at;
	if (Math.abs(moved) > 1) seen.push(`${from.key}, "${from.name}", by ${by}: moved ${moved} px. Before: ${was}. After: ${await layout()}`);
	expect(Math.abs(moved), 'the pressed name moved').toBeLessThanOrEqual(1);
	seen.push(`${from.key}, "${from.name}", by ${by}: opened; back with ${rows} rows open, the same height and the focus on it`);
}

/** Picks an agent in "Showing" and waits until the section has read for it. */
export async function chooseAgent(page: Page, name: string, by: By) {
	await press(page, page.getByRole('button', { name: /Showing:/ }), by);
	await page.getByRole('combobox', { name: 'Search projects and agents' }).fill(name);
	await press(page, page.getByRole('option', { name: new RegExp(`^${name}`) }).first(), by);
	await expect(page.locator('.agent-chip')).toContainText(name);
	await expect(section(page).locator('.refreshing.on')).toHaveCount(0);
	await page.waitForTimeout(800);
}
