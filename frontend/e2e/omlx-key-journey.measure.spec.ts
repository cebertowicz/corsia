/**
 * Touch-target measurement for the oMLX key journey (design review B3). Capture only: CORSIA_MEASURE_OMLX_KEY=1 CORSIA_RECORD_DIR=<dir>.
 * The row action's 44 px hit area is an invisible `::after`, so its box from getBoundingClientRect is the small visible one; the
 * hit area is measured by asking elementFromPoint, at the corners of a 44 px square centred on the action, what the point lands on.
 */
import { mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import type { Locator, Page } from '@playwright/test';
import { test } from './support/test';
import { loginByUrl, openSettings } from './support/corsia';
import { mockServers } from './support/omlxKeyJourneyFixtures';

const out = process.env.CORSIA_RECORD_DIR ?? 'test-results/omlx-key-journey-measure';
const touch = process.env.CORSIA_MEASURE_TOUCH !== '0';
test.use(touch
	? { viewport: { width: 393, height: 852 }, hasTouch: true, isMobile: true, seedPerTest: true }
	: { viewport: { width: 1440, height: 900 }, seedPerTest: true });

const box = async (l: Locator) => {
	const b = await l.boundingBox();
	return b ? { w: Math.round(b.width * 10) / 10, h: Math.round(b.height * 10) / 10 } : null;
};

/** Of the points on a 44 px square centred on the element (centre and 4 corners inset 1 px), how many land on the element or inside it. */
const hitArea = (page: Page, l: Locator) => l.evaluate((el) => {
	const r = el.getBoundingClientRect();
	const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
	const pts = [[0, 0], [-21, -21], [21, -21], [-21, 21], [21, 21]].map(([dx, dy]) => [cx + dx, cy + dy]);
	const hits = pts.map(([x, y]) => { const t = document.elementFromPoint(x, y); return !!t && (t === el || el.contains(t)); });
	return { hits, all: hits.every(Boolean) };
});

test.describe(`oMLX key journey touch measurement (${touch ? 'touch 393' : 'mouse 1440'})`, () => {
	test.skip(process.env.CORSIA_MEASURE_OMLX_KEY !== '1', 'Capture-only.');
	test.setTimeout(120_000);

	test('measure', async ({ page }, info) => {
		test.skip(info.project.name === 'chromium-mobile', 'sets its own viewport on the desktop project');
		await mockServers(page);
		await loginByUrl(page, { waitForComposer: false });
		await openSettings(page);
		await page.getByRole('button', { name: 'Providers' }).click();
		const card = (id: string) => page.locator(`[data-server-card="${id}"]`);
		await card('ns-needs-short').scrollIntoViewIfNeeded();
		const r: Record<string, unknown> = { mode: touch ? 'touch 393' : 'mouse 1440' };
		const add = card('ns-needs-short').getByRole('button', { name: 'Add key' });
		r.rowAddKey = { box: await box(add), hitArea44: await hitArea(page, add) };
		const replace = card('ns-refused').getByRole('button', { name: 'Replace key' });
		r.rowReplaceKey = { box: await box(replace), hitArea44: await hitArea(page, replace) };
		await card('ns-refused').getByRole('button', { name: 'Replace key' }).click();
		const input = page.locator('#omlx-server-key');
		r.keyInput = await box(input);
		const save = page.getByRole('button', { name: 'Save', exact: true });
		r.save = { box: await box(save), hitArea44: await hitArea(page, save) };
		const del = page.getByRole('button', { name: 'Delete key' });
		r.deleteKey = { box: await box(del), hitArea44: await hitArea(page, del) };
		const close = page.getByRole('button', { name: 'Close' }).first();
		r.close = { box: await box(close), hitArea44: await hitArea(page, close) };
		mkdirSync(out, { recursive: true });
		writeFileSync(join(out, touch ? 'touch-393.json' : 'mouse-1440.json'), JSON.stringify(r, null, 2));
	});
});
