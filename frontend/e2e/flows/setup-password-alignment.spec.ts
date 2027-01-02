import { test } from '../support/test';
import { expect, type Locator, type Route } from '@playwright/test';

// Side by side, an error under one of the two boxes must not move the other's label or box.
test('the two password boxes stay level whichever one shows an error', async ({ page }, testInfo) => {
	test.skip(testInfo.project.name === 'chromium-mobile', 'The boxes stack on a phone, so there is no pair to keep level.');
	await page.setViewportSize({ width: 1280, height: 900 });
	await page.route(/^https?:\/\/[^/]+\/api\//, (route: Route) => {
		const path = new URL(route.request().url()).pathname;
		return route.fulfill({ json: path === '/api/auth/status' ? { has_users: false }
			: path === '/api/setup/status' ? { apple_silicon: true, macos_supported: true, local_eligible: false, work_folder: '~/CORSIA' } : {} });
	});
	await page.goto('/');
	await page.getByRole('button', { name: 'Continue', exact: true }).click();
	const first = page.getByLabel('Password', { exact: true });
	const second = page.getByLabel('Confirm password', { exact: true });
	const labels = page.locator('.passwords label');
	const top = async (part: Locator) => (await part.boundingBox())!.y;
	const states = [
		{ name: 'neither', values: ['long-enough', 'long-enough'], errors: 0 },
		{ name: 'left', values: ['short', 'short'], errors: 1 },
		{ name: 'right', values: ['long-enough', 'different'], errors: 1 },
		{ name: 'both', values: ['short', 'different'], errors: 2 },
	];
	for (const state of states) {
		await first.fill(state.values[0]);
		await second.fill(state.values[1]);
		await page.getByLabel('Full name', { exact: true }).focus();
		await expect(page.locator('.passwords [role="alert"]')).toHaveCount(state.errors);
		expect(await top(second), `${state.name}: boxes`).toBeCloseTo(await top(first), 0);
		expect(await top(labels.nth(1)), `${state.name}: labels`).toBeCloseTo(await top(labels.nth(0)), 0);
	}
});
