import { test } from '../support/test';
import { expect, type Page } from '@playwright/test';
import { createThread, loginByUrl, saveEvidenceScreenshot, sidebarThread, waitForWsConnected } from '../support/corsia';

/**
 * With reduced motion on, a pinned notice holds one position and its button works on the first tap.
 *
 * The notice picks how its text fits by changing its layout and measuring it in the same frame (toastFit.ts). A
 * transition on anything inside it makes that read return the old layout, and the notice then swings between two fits.
 */
type Notice = { message: string; detail?: string; time?: string; type: 'error' | 'progress'; action?: string };

const NOTICES: Record<string, Notice> = {
	'one line': { type: 'error', message: 'Couldn’t stop the local model download', action: 'Details' },
	'two lines': { type: 'error', message: 'Couldn’t start the update', detail: 'CORSIA is still finishing earlier work', action: 'Details' },
	'ticking time': { type: 'progress', message: 'Pausing agents · 12 of 18', time: '12:34' },
};
const PHONE_WIDTHS = [320, 344, 360, 375, 393, 412, 430];

const presses = (page: Page) => page.evaluate(() => (window as unknown as { noticePresses: number }).noticePresses);

async function pin(page: Page, notice: Notice) {
	await page.evaluate(async () => (await import('/src/lib/stores/toast.ts')).toasts.unpin('fit'));
	await expect(page.locator('.toast--pinned')).toHaveCount(0);
	await page.evaluate(async (spec) => {
		const { toasts } = await import('/src/lib/stores/toast.ts');
		const counted = window as unknown as { noticePresses: number };
		counted.noticePresses = 0;
		toasts.pin('fit', { ...spec, action: spec.action ? { label: spec.action, run: () => { counted.noticePresses += 1; } } : undefined });
	}, notice);
	await expect(page.locator('.toast--pinned')).toBeVisible();
	await page.waitForTimeout(300);
}

/** Every place the notice and its controls are painted at over 90 frames; one entry means it held still. */
function placesOver90Frames(page: Page) {
	return page.evaluate(() => new Promise<string[]>((done) => {
		const seen = new Set<string>();
		let frame = 0;
		const read = () => {
			const parts = [...document.querySelectorAll('.toast--pinned, .toast--pinned .toast-line, .toast--pinned button')];
			seen.add(parts.map((part) => {
				const box = part.getBoundingClientRect();
				return [box.x, box.y, box.width, box.height].map((value) => value.toFixed(1)).join(' ');
			}).join(' | '));
			if (++frame < 90) requestAnimationFrame(read);
			else done([...seen]);
		};
		requestAnimationFrame(read);
	}));
}

test.describe('@flow:pinned-notice-reduced-motion a pinned notice stays put', () => {
	test.beforeEach(({}, testInfo) => {
		test.skip(testInfo.project.name !== 'chromium-desktop', 'each test sets its own widths');
	});

	test.describe('on a phone', () => {
		test.use({ hasTouch: true, viewport: { width: 393, height: 851 } });

		for (const [name, notice] of Object.entries(NOTICES)) {
			test(`${name}: one position for 90 frames, and the first tap works`, async ({ page }, testInfo) => {
				test.setTimeout(90_000);
				await page.emulateMedia({ reducedMotion: 'reduce' });
				await loginByUrl(page);
				for (const width of PHONE_WIDTHS) {
					await page.setViewportSize({ width, height: 851 });
					await pin(page, notice);
					expect.soft(await placesOver90Frames(page), `places at ${width} px`).toHaveLength(1);
					// Before the tap: pressing the button closes the notice.
					if (width === 393) await saveEvidenceScreenshot(page, testInfo, `pinned-notice-${name.replace(' ', '-')}-393`, { fullPage: false });
					if (notice.action) {
						// A real tap where the button is drawn now: a locator tap would wait for the button to stop moving.
						const box = (await page.locator('.toast--pinned .toast-action').boundingBox())!;
						await page.touchscreen.tap(box.x + box.width / 2, box.y + box.height / 2);
						await expect.configure({ soft: true }).poll(() => presses(page), { message: `first tap at ${width} px`, timeout: 2_000 }).toBe(1);
					}
				}
			});
		}
	});

	test('it still follows the bar above it and the column it is centred on', async ({ page, request }) => {
		test.setTimeout(60_000);
		await page.emulateMedia({ reducedMotion: 'reduce' });
		const title = `pinned-notice-${Date.now()}`;
		await createThread(request, title);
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
		await pin(page, NOTICES['one line']);
		const centre = async (selector: string) => {
			const box = (await page.locator(selector).first().boundingBox())!;
			return box.x + box.width / 2;
		};
		const offColumn = async () => Math.abs((await centre('.toast--pinned')) - (await centre('.chat-content')));
		await expect.poll(offColumn).toBeLessThan(1);
		const wide = await centre('.toast--pinned');

		// The side panel takes part of the window, so the chat column narrows and its centre moves.
		await page.getByRole('button', { name: 'Open browser', exact: true }).click();
		await expect(page.locator('.leaf-body')).toBeVisible();
		await expect.poll(offColumn).toBeLessThan(1);
		expect(wide - (await centre('.toast--pinned')), 'the notice moved with its column').toBeGreaterThan(50);

		// The Reconnecting notice makes the bar above taller, so the pinned notice moves down under it.
		const before = (await page.locator('.toast--pinned').boundingBox())!;
		holdReconnect = true;
		if (!dropConnection) throw new Error('Expected an authenticated WebSocket');
		await dropConnection();
		await expect(page.locator('.notice.connection')).toBeVisible();
		await expect.poll(async () => {
			const bar = (await page.locator('.notice.connection').boundingBox())!;
			return Math.abs((await page.locator('.toast--pinned').boundingBox())!.y - (bar.y + bar.height + 8));
		}).toBeLessThan(1.5);
		expect((await page.locator('.toast--pinned').boundingBox())!.y).toBeGreaterThan(before.y + 10);
		expect(await placesOver90Frames(page)).toHaveLength(1);
	});
});
