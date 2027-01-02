import { expect, type APIRequestContext, type Page } from '@playwright/test';
import {
	countButton, droppableSocket, enterMeasurement, FAILURE, listItems, madeLink, openAndReturn, openList, PROJECT, section, seedScope, serveMeasurement, showAll, type Seeded,
} from '../support/corrected-mistakes-fixture';
import { selectProjectScope } from '../support/measurement-fixture';
import { arrangeOverview, overviewStates } from './corrected-overview';

// Each shot shows this section alone: the runner shoots the top and the bottom of the page, and the section sits in
// the middle of it. Frames with the sections around it in view come from corrected-mistakes-first-day.spec.ts.
const ALONE = '.measurement-page > :not(header):not([data-testid="measurement-corrected-mistakes"]) { display: none !important; }';

const ALL = ['ideal', 'sorted', 'waiting', 'set-aside', 'all-open', 'kinds', 'long', 'one', 'first', 'agent', 'unasked', 'empty', 'empty-project', 'empty-agent', 'empty-page',
	'many', 'loading', 'refresh', 'error', 'refresh-error', 'offline', 'list-loading', 'list-error', 'row-error', 'stale', 'list-stale', 'returned', ...overviewStates];
/** CORRECTED_STATES=a,b captures part of the states, to keep a run inside the runner's time limit. */
export const states = process.env.CORRECTED_STATES ? process.env.CORRECTED_STATES.split(',').filter((state) => ALL.includes(state)) : ALL;
export const scrollAnchor = '[data-testid="measurement-corrected-mistakes"] h3';

/** What is pressed once the section has settled. */
export async function arrange(page: Page, state: string) {
	await arrangeOverview(page, state);
	if (['sorted', 'kinds', 'long', 'one', 'agent', 'many'].includes(state)) await openList(page, 'sorted');
	if (state === 'waiting') await openList(page, 'waiting');
	if (state === 'set-aside') await openList(page, 'set_aside');
	if (state === 'all-open') for (const list of ['waiting', 'sorted', 'set_aside'] as const) await openList(page, list);
	if (state === 'kinds') await showAll(page, 'sorted');
	if (state === 'list-loading') { await countButton(page, 'sorted').click(); await expect(countButton(page, 'sorted')).toHaveAttribute('aria-busy', 'true'); }
	if (state === 'list-error') { await countButton(page, 'sorted').click(); await expect(section(page)).toContainText('Couldn’t load this list.'); }
	if (state === 'row-error') {
		await openList(page, 'sorted');
		await page.route('**/api/delegation/threads/*/status*', (route) => route.fulfill({ status: 500, json: FAILURE }));
		await madeLink(listItems(page, 'sorted').nth(1)).click();
		await expect(listItems(page, 'sorted').nth(1)).toContainText(`Reference: ${FAILURE.reference}`);
	}
	if (state === 'stale' || state === 'list-stale') {
		await openList(page, 'sorted');
		await page.route(state === 'stale' ? /\/corrected-mistakes\/overview\?/ : /\/corrected-mistakes\/list\?/, (route) => route.fulfill({ status: 500, json: FAILURE }));
		await openAndReturn(page, 'sorted', 2);
		await expect(section(page)).toContainText('Couldn’t refresh.');
	}
	if (state === 'returned') {
		await openList(page, 'sorted');
		await openAndReturn(page, 'sorted', 2);
		await expect(madeLink(listItems(page, 'sorted').nth(2))).toBeFocused();
	}
}

export async function openState(page: Page, seeded: Seeded, state: string, around = false) {
	// These three start as the usual screen and then something happens to it.
	const later = ['refresh', 'refresh-error', 'offline'].includes(state);
	const drop = ['offline', 'stale'].includes(state) ? await droppableSocket(page) : null;
	let secondRead = false;
	await serveMeasurement(page, seeded, later ? 'ideal' : state, async () => {
		if (!secondRead) return null;
		if (state === 'refresh') await new Promise<never>(() => {});
		return { status: 500 };
	}, around);
	await enterMeasurement(page, later ? 'ideal' : state);
	if (state === 'refresh' || state === 'refresh-error') {
		secondRead = true;
		const failed = state === 'refresh-error' ? page.waitForResponse((response) => response.url().includes('/corrected-mistakes') && response.status() === 500) : null;
		await selectProjectScope(page, PROJECT);
		if (failed) { await failed; await expect(section(page)).toContainText('Couldn’t load your corrections. Retry'); await expect(section(page).locator('.refreshing.on')).toHaveCount(0); }
		else await expect(section(page).locator('.refreshing.on')).toHaveCount(1);
	}
	if (drop && state === 'offline') {
		await drop();
		await expect(page.locator('.status-notices .notice.connection')).toBeVisible();
	}
	await arrange(page, state);
	await expect(section(page)).toBeVisible();
	return drop;
}

export async function seed(page: Page, request: APIRequestContext) {
	const seeded = await seedScope(request);
	const open = async (target: Page, state?: string) => { await openState(target, seeded, state ?? 'ideal'); await target.addStyleTag({ content: ALONE }); };
	await open(page, states[0]);
	return open;
}
