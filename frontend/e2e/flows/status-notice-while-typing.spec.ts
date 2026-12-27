import { test } from '../support/test';
import { expect } from '@playwright/test';
import { createThread, loginByUrl, sidebarThread, waitForWsConnected } from '../support/corsia';
import { seedMockResponses } from '../support/mock';
import { setFocusMode } from '../support/focusMode';

test.afterEach(async ({ request }) => { await setFocusMode(request, true); });

/**
 * A status notice comes and goes over a chat without moving what the person reads, whether or not the message box has
 * focus. On a phone that focus opens the keyboard, and the chat gives up its room under the header while it is open.
 */
test('@flow:status-notice-while-typing a notice leaves the chat text where it is', async ({ page, request }) => {
	test.setTimeout(120_000);
	await setFocusMode(request, false);
	const title = `notice-typing-${Date.now()}`;
	await createThread(request, title);
	await seedMockResponses(request, [{ content: Array.from({ length: 60 }, (_, i) => `Paragraph ${i + 1}.`).join('\n\n'), finish_reason: 'stop' }]);
	await loginByUrl(page);
	if ((page.viewportSize()?.width ?? 0) <= 768) await page.getByRole('button', { name: 'Toggle sidebar' }).click();
	await sidebarThread(page, title).click();
	await waitForWsConnected(page);
	const box = page.getByRole('textbox', { name: 'Message CORSIA' });
	await box.fill('Write sixty short paragraphs.');
	await box.press('Meta+Enter');
	const row = page.getByText('Paragraph 40.', { exact: true });
	await expect(row).toBeAttached({ timeout: 30_000 });
	await expect(page.locator('[aria-label="Stop turn"]')).toHaveCount(0, { timeout: 30_000 });

	const list = page.locator('.messages');
	const place = () => row.evaluate((element) => element.getBoundingClientRect().top);
	const short = () => list.evaluate((el) => el.scrollHeight - el.scrollTop - el.clientHeight);
	const inset = () => list.evaluate((el) => parseFloat(getComputedStyle(el).getPropertyValue('--status-reading-height')) || 0);
	const setNotice = (on: boolean) => page.evaluate(async (shown) => {
		const { securityAlert } = await import('/src/lib/stores/connection.ts' as string);
		securityAlert.set(shown ? { date: '2026-01-01', vulns: 2, errors: 1, report: '/audit.md' } : null);
	}, on);

	for (const typing of [false, true]) {
		for (const end of [false, true]) {
			if (typing) await box.focus();
			else await box.blur();
			await page.waitForTimeout(500); // the keyboard's own changes to the chat, two frames and a timer
			await list.evaluate((el, atEnd) => { el.scrollTop = atEnd ? el.scrollHeight : el.scrollHeight / 2; }, end);
			await page.waitForTimeout(500); // a notice makes room only once scrolling has rested
			const where = `${typing ? 'typing' : 'reading'}, ${end ? 'at the newest message' : 'further up'}`;
			const before = await place();
			await setNotice(true);
			await expect.poll(inset, where).toBeGreaterThan(0);
			expect(Math.abs((await place()) - before), `${where}: notice arrives`).toBeLessThanOrEqual(1);
			await page.waitForTimeout(500);
			await setNotice(false);
			await expect.poll(inset, where).toBe(0);
			expect(Math.abs((await place()) - before), `${where}: notice leaves`).toBeLessThanOrEqual(1);
			if (end) expect(await short(), `${where}: still at the newest message`).toBeLessThanOrEqual(1);
		}
	}
});
