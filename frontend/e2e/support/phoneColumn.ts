import { expect, type Page } from '@playwright/test';

/**
 * Waits until the main column is back in place after the phone sidebar closed.
 *
 * The open sidebar holds the column 320 px aside. A press on anything in it then scrolls the shell sideways to reach
 * it, and the shell stays scrolled after the sidebar closes, so every later frame is of a shifted screen. The column's
 * `open` class goes a frame before its box moves back, so the class is not the thing to wait for: its box is.
 */
export async function mainColumnAtRest(page: Page): Promise<void> {
	await expect
		.poll(() => page.locator('main.main').evaluate((main) => Math.round(main.getBoundingClientRect().left)))
		.toBe(0);
}
