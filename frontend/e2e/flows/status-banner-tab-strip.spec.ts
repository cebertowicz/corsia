import { test } from '../support/test';
import { expect } from '@playwright/test';
import { createSession, loginByUrl, saveEvidenceScreenshot, sidebarThread, waitForWsConnected } from '../support/corsia';

/**
 * A status notice and the pane's tab strip never overlap.
 *
 * The strip lives in the shared header band and the notice floats just under it, over the content, so
 * neither the strip nor the pane's content moves when a notice appears.
 */
test.describe('@flow:status-banner-tab-strip tab strip stays in the header band', () => {
	test('the Reconnecting notice sits below the open tab pill', async ({ page, request }, testInfo) => {
		test.skip((page.viewportSize()?.width ?? 0) <= 1024, 'the expanded strip is a desktop surface');
		const title = `banner-strip-${Date.now()}`;
		await createSession(request, title);
		await page.setViewportSize({ width: 1440, height: 900 });
		await loginByUrl(page);
		await sidebarThread(page, title).click();
		await waitForWsConnected(page);
		await page.getByRole('button', { name: 'Open browser', exact: true }).click();
		const pill = page.locator('.canvas-header-strip .tab-wrap');
		await expect(pill).toBeVisible();
		const before = (await pill.boundingBox())!;
		const bodyBefore = (await page.locator('.leaf-body').boundingBox())!;

		await page.evaluate(async () => {
			const connection = await import('/src/lib/stores/connection.ts');
			connection.connectionState.set('disconnected');
		});
		const notice = page.locator('.notice.connection');
		await expect(notice).toBeVisible();
		await saveEvidenceScreenshot(page, testInfo, 'status-banner-tab-strip');

		const noticeBox = (await notice.boundingBox())!;
		const after = (await pill.boundingBox())!;
		// The pill keeps its place in the header band, clear of the notice underneath.
		expect(after.y + after.height).toBeLessThanOrEqual(noticeBox.y + 0.5);
		expect(Math.abs(after.y - before.y)).toBeLessThan(1);
		// The notice floats over the pane, so its content does not move, and the notice's own button stays reachable.
		const body = (await page.locator('.leaf-body').boundingBox())!;
		expect(Math.abs(body.y - bodyBefore.y)).toBeLessThan(1);
		const retry = page.getByRole('button', { name: 'Retry' });
		const retryBox = (await retry.boundingBox())!;
		expect(await page.evaluate(([x, y]) => document.elementFromPoint(x, y)?.textContent?.trim(), [retryBox.x + retryBox.width / 2, retryBox.y + retryBox.height / 2])).toBe('Retry');
	});
});
