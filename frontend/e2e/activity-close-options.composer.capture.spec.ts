import { execSync } from 'node:child_process';
import path from 'node:path';
import { test, expect } from './support/test';
import type { Page, TestInfo } from '@playwright/test';
import { createSession, openAppPastLanding, sidebarThread } from './support/corsia';
import { uniqueTitle } from './support/reviewFixtures';

/**
 * The chat's own composer, framed at the widths the Activity band's comment field is framed at, so the two can be
 * measured beside each other (round 1 F7: the existing-action comparison row was left unchecked). The composer is
 * the box a person types to an agent in a chat; nothing here changes it, it is only measured.
 */
const head = execSync('git rev-parse --short=7 HEAD', { encoding: 'utf8' }).trim();
// A name per width: the widths share one database, and two threads with the same name make the sidebar's two rows
// indistinguishable, so the click that opens the chat could land on either.
const titleAt = (width: number) => uniqueTitle(`Composer ${width}`);

async function capture(page: Page, info: TestInfo, name: string) {
	expect(execSync('git status --porcelain', { encoding: 'utf8' }).trim(), 'the checkout is clean').toBe('');
	await expect(page.locator('.version-overlay')).toContainText(`b ${head}`);
	await expect(page.locator('.version-overlay')).not.toContainText('†');
	await page.screenshot({ path: path.join(process.env.PE_FRAME_DIR ?? info.outputDir, `${name}-${head}.png`), fullPage: true, animations: 'disabled' });
}

/** The composer's own box, so its height and width can be read beside the band's field. Its input is a
 * contenteditable, not a textarea: the box the numbers describe is the composer's, inside the floater. */
async function composerNumbers(page: Page) {
	return page.locator('.composer').first().evaluate((node) => {
		const box = node.getBoundingClientRect();
		const floater = node.closest('.input-floater')?.getBoundingClientRect();
		return {
			box: Math.round(box.width), height: Math.round(box.height),
			floater: floater ? Math.round(floater.width) : null, floaterHeight: floater ? Math.round(floater.height) : null,
		};
	});
}

for (const width of [1440, 1100, 900, 769, 393]) {
	test(`@surface:attention the chat composer at ${width}`, async ({ page, request }, info) => {
		test.skip(info.project.name !== 'chromium-desktop');
		const title = titleAt(width);
		await createSession(request, title);
		await page.setViewportSize({ width, height: width === 393 ? 852 : 900 });
		await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
		await openAppPastLanding(page);
		if (width === 393) await page.getByRole('button', { name: 'Toggle sidebar' }).click();
		await sidebarThread(page, title).click();
		await expect(page.locator('.input-floater').first()).toBeVisible();
		// The composer's own field: a contenteditable labelled for what a person types into it.
		await page.getByRole('textbox', { name: 'Message CORSIA' }).fill('The permit office moved online; renew it there.');
		await capture(page, info, `chat-composer-${width}`);
		console.info('COMPOSER_NUMBERS', JSON.stringify({ width, ...(await composerNumbers(page)) }));
	});
}