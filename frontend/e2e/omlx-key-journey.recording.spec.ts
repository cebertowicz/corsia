/**
 * A recording of the oMLX key journey, for the design review of its changed transitions: Add key from the row, type, Save pending,
 * success (the gear closes and the row answers); Save refused; Delete key with its confirmation. The real app on a disposable mock
 * instance; the servers are route mocks (`support/omlxKeyJourneyFixtures.ts`).
 * Capture only: CORSIA_RECORD_OMLX_KEY=1 CORSIA_RECORD_WIDTH=1440|393 CORSIA_RECORD_DIR=<dir>.
 */
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { expect, type Page } from '@playwright/test';
import { test } from './support/test';
import { loginByUrl, openSettings } from './support/corsia';
import { mockServers, REFUSED_KEY } from './support/omlxKeyJourneyFixtures';

const out = process.env.CORSIA_RECORD_DIR ?? 'test-results/omlx-key-journey-recording';
const beat = (page: Page, ms = 900) => page.waitForTimeout(ms);

// One width per run (CORSIA_RECORD_WIDTH=1440 or 393): the video is sized from the viewport the context opens with.
const width = Number(process.env.CORSIA_RECORD_WIDTH ?? 1440);
test.use({ video: 'on', viewport: { width, height: width === 1440 ? 900 : 852 }, colorScheme: 'light', seedPerTest: true });

{
	test.describe(`oMLX key journey recording at ${width}`, () => {
		test.skip(process.env.CORSIA_RECORD_OMLX_KEY !== '1', 'Capture-only; enable explicitly when producing the recording.');
		test.setTimeout(180_000);

		test('add, refused, delete', async ({ page }, info) => {
			test.skip(info.project.name === 'chromium-mobile', 'sets its own viewport on the desktop project');
			// The check against the server takes a moment, so the pending state is on screen long enough to see.
			await mockServers(page, { putDelayMs: 1800 });
			await loginByUrl(page, { waitForComposer: false });
			await openSettings(page);
			await page.getByRole('button', { name: 'Providers' }).click();
			const card = (id: string) => page.locator(`[data-server-card="${id}"]`);
			await expect(card('ns-needs-short')).toBeVisible();
			await card('ns-needs-short').scrollIntoViewIfNeeded();
			await beat(page);

			// 1. Add key from the row, type, Save (pending), success: the gear closes and the row answers.
			await card('ns-needs-short').getByRole('button', { name: 'Add key' }).click();
			await expect(page.locator('#omlx-server-key')).toBeFocused();
			await beat(page);
			await page.locator('#omlx-server-key').pressSequentially('omlx-key-example-1234', { delay: 60 });
			await beat(page, 600);
			await page.getByRole('button', { name: 'Save', exact: true }).click();
			await expect(page.getByRole('button', { name: 'Saving…' })).toBeVisible();
			await beat(page, 2600);
			await expect(page.locator('.modal-layer')).toHaveCount(0);
			// The row's Add key went with its line: focus is on that server's gear, not the page body.
			await expect(card('ns-needs-short').getByRole('button', { name: 'Settings' })).toBeFocused();
			await beat(page, 1800);

			// 2. Save, then refused: the line appears under the field and the typed key stays.
			await card('ns-needs').scrollIntoViewIfNeeded();
			await card('ns-needs').getByRole('button', { name: 'Add key' }).click();
			await beat(page);
			await page.locator('#omlx-server-key').pressSequentially(REFUSED_KEY, { delay: 60 });
			await page.getByRole('button', { name: 'Save', exact: true }).click();
			await expect(page.locator('.err.error-text')).toBeVisible({ timeout: 10_000 });
			await beat(page, 2000);
			await page.keyboard.press('Escape');
			await expect(page.locator('.modal-layer')).toHaveCount(0);
			await beat(page);

			// 3. Replace key, then Delete key: it asks first, names the server and what follows.
			await card('ns-refused').scrollIntoViewIfNeeded();
			await card('ns-refused').getByRole('button', { name: 'Replace key' }).click();
			await beat(page);
			await page.getByRole('button', { name: 'Delete key' }).click();
			await expect(page.getByRole('alertdialog')).toBeVisible();
			await beat(page, 2000);
			await page.getByRole('alertdialog').getByRole('button', { name: 'Delete key' }).click();
			await expect(page.locator('.modal-layer')).toHaveCount(0);
			await card('ns-refused').scrollIntoViewIfNeeded();
			await beat(page, 2200);

			mkdirSync(out, { recursive: true });
			await page.close();
			await page.video()?.saveAs(join(out, `recording-${width}.webm`));
		});
	});
}
