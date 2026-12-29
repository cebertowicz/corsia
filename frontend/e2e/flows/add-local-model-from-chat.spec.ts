import { test } from '../support/test';
import { expect, type Locator } from '@playwright/test';
import { capture, fixtureOwnershipState, recommendations, server, studioPickerModel } from '../support/addLocalModel';
import { loginByUrl } from '../support/corsia';

// Not an oMLX model: the picker offers "Add a local model" only when it lists none.
const cloudPickerModel = {
	...studioPickerModel,
	id: 'claude-code/opus', selector: 'claude-code/opus', litellm_model: 'claude-code/opus',
	name: 'Claude Code · Opus', display_name: 'Opus', connection: 'claude-code', provider: 'claude-code', backend: 'cc',
	server_name: undefined, is_local: false,
};

// The desktop project presses with a mouse, the phone project with a finger.
test('the Add model window opened from the chat stays open while its controls are pressed', async ({ page, hasTouch }) => {
	const size = hasTouch ? { width: 393, height: 852 } : { width: 1440, height: 900 };
	await page.setViewportSize(size);
	const press = (control: Locator) => hasTouch ? control.tap() : control.click();
	const pressAt = (x: number, y: number) => hasTouch ? page.touchscreen.tap(x, y) : page.mouse.click(x, y);

	const source = { source: 'omlx', name: 'Local model', state: 'ready', eligible: true, corsia_omlx: true, corsia_omlx_online: true };
	await fixtureOwnershipState(page, [server], source, [cloudPickerModel]);
	const picked = recommendations.models[0];
	const requested: unknown[] = [];
	await page.route('**/api/providers/local/downloads', async (route) => {
		if (route.request().method() !== 'POST') return route.fulfill({ json: [] });
		requested.push(route.request().postDataJSON());
		return route.fulfill({ json: { ok: true } });
	});
	// Once asked for, the download is under way.
	await page.route('**/api/providers/sources', async (route) => route.fulfill({ json: { sources: [{
		...source, settings_download: requested.length ? { repository: picked.repository, name: picked.name, percent: 5, failed: false } : null,
	}] } }));

	await loginByUrl(page);
	await press(page.locator('button.model-chip'));
	const picker = page.locator('.model-sheet');
	const add = picker.getByRole('button', { name: 'Add a local model', exact: true });
	await press(add);
	const dialog = page.getByRole('dialog', { name: 'Add model' });
	await expect(dialog.getByRole('button', { name: /Download/ })).toHaveCount(recommendations.models.length);

	await press(dialog.getByRole('radio', { name: 'Speed', exact: true }));
	await expect(dialog.getByRole('radio', { name: 'Speed', exact: true })).toBeChecked();
	await capture(page, `g-chat-speed-${size.width}`);

	await press(dialog.locator('section').filter({ hasText: picked.name }).getByRole('button', { name: /Download/ }));
	await expect(dialog).toContainText(`${picked.name} is downloading.`);
	expect(requested).toEqual([{ repository: picked.repository }]);
	for (const colorScheme of ['dark', 'light'] as const) {
		await page.emulateMedia({ colorScheme });
		await capture(page, `g-chat-downloading-${size.width}-${colorScheme}`);
	}

	// A press beside the window closes it alone.
	await pressAt(4, 4);
	await expect(page.locator('.modal-layer')).toHaveCount(0);
	await expect(picker).toBeVisible();
	await capture(page, `g-chat-picker-after-${size.width}`);

	// The next press outside closes the picker, even one made while the window is still fading.
	await press(add);
	await expect(dialog.getByRole('radio', { name: 'Speed', exact: true })).toBeVisible();
	await pressAt(4, 4);
	await pressAt(size.width / 2, 120);
	await expect(picker).toHaveCount(0);
});
