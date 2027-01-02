import { test, expect } from '../support/test';
import { chatWithItem, isPhone, openActivity, row } from '../support/activityItems';
import { loginByUrl } from '../support/corsia';
import { loaded, measure } from '../support/sidewaysScroll';

test('nothing scrolls sideways at 393px with an Activity item open', async ({ page, request }) => {
	test.skip(!isPhone(), 'the phone guard runs once, on the phone project');
	await page.setViewportSize({ width: 393, height: 851 });
	const { item } = await chatWithItem(page, request, 'walter');
	await loginByUrl(page, { waitForComposer: false });
	await openActivity(page);
	await row(page, 'Check walter').click();
	const offenders = await measure(page, async () => {
		await expect(page.locator('.pane-col .cm-content'), 'the item shows its document').toContainText(item.body);
		await loaded(page, '.pane-col');
	});
	expect(offenders, 'regions that scroll sideways with an item open').toEqual([]);
});
