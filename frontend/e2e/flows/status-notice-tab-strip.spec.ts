import { test } from '../support/test';
import { expect } from '@playwright/test';
import { createThread, loginByUrl, saveEvidenceScreenshot, sidebarThread, waitForWsConnected } from '../support/corsia';

/**
 * A status notice, the pane's tab strip and a toast never overlap.
 *
 * The strip lives in the shared header band and the notice floats just under it, over the chat. The pane beside the
 * chat takes no room for it and is not covered by it, and a toast lands under the notice once its entrance ends.
 */
test.describe('@flow:status-notice-tab-strip tab strip stays in the header band', () => {
	test('the Reconnecting notice sits below the open tab pill and above the content and toasts', async ({ page, request }, testInfo) => {
		test.skip((page.viewportSize()?.width ?? 0) <= 1024, 'the expanded strip is a desktop surface');
		const title = `banner-strip-${Date.now()}`;
		await createThread(request, title);
		await page.setViewportSize({ width: 1440, height: 900 });
		let dropConnection: (() => Promise<void>) | undefined;
		let holdReconnect = false;
		await page.routeWebSocket((url) => url.pathname === '/ws', (socket) => {
			if (holdReconnect) return;
			socket.connectToServer();
			dropConnection = () => socket.close();
		});
		await loginByUrl(page);
		await sidebarThread(page, title).click();
		await waitForWsConnected(page);
		await page.getByRole('button', { name: 'Open browser', exact: true }).click();
		const pill = page.locator('.canvas-header-strip .tab-wrap');
		await expect(pill).toBeVisible();
		const before = (await pill.boundingBox())!;
		const body = page.locator('.leaf-body');
		const bodyBefore = (await body.boundingBox())!;

		// Lose the authenticated socket and leave the replacement handshake pending.
		holdReconnect = true;
		if (!dropConnection) throw new Error('Expected an authenticated WebSocket');
		await dropConnection();
		const notice = page.locator('.notice.connection');
		await expect(notice).toBeVisible();
		// Wait out the entrance: the notice's drop and the content's padding both end at --dur-tight.
		// The entrance fills forwards, so it stays listed once it ends: wait for it to finish, not to disappear.
		await page.waitForFunction(() => document.querySelector('.notice.connection')?.getAnimations().every((animation) => animation.playState === 'finished'));
		await page.waitForTimeout(200);
		const noticeBox = (await notice.boundingBox())!;
		const noticeBottom = noticeBox.y + noticeBox.height;

		// The pill keeps its place in the header band, clear of the notice underneath.
		const after = (await pill.boundingBox())!;
		expect(after.y + after.height).toBeLessThanOrEqual(noticeBox.y + 0.5);
		expect(Math.abs(after.y - before.y)).toBeLessThan(1);
		// The notice stays over the chat: the pane's content keeps its place, and the notice ends before the pane starts.
		const bodyAfter = (await body.boundingBox())!;
		expect(Math.abs(bodyAfter.y - bodyBefore.y), 'the pane stays put').toBeLessThan(1);
		expect(bodyAfter.x, 'the notice covers no part of the pane').toBeGreaterThanOrEqual(noticeBox.x + noticeBox.width - 0.5);
		const retry = page.getByRole('button', { name: 'Retry' });
		const retryBox = (await retry.boundingBox())!;
		expect(await page.evaluate(([x, y]) => document.elementFromPoint(x, y)?.textContent?.trim(), [retryBox.x + retryBox.width / 2, retryBox.y + retryBox.height / 2])).toBe('Retry');

		// A toast sits --space-2 (8px) under the notice's settled position.
		await page.evaluate(async () => {
			const toast = await import('/src/lib/stores/toast.ts');
			toast.toasts.show('Saved', 'info', 10_000);
		});
		const toastBox = page.locator('.toast-container');
		await expect(page.locator('.toast').first()).toBeVisible();
		const containerTop = (await toastBox.boundingBox())!.y;
		expect(Math.abs(containerTop - (noticeBottom + 8))).toBeLessThan(1);
		await saveEvidenceScreenshot(page, testInfo, 'status-notice-tab-strip');
	});
});
