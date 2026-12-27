import type { Page } from '@playwright/test';
import { test, expect } from '../support/test';
import { allowSaves, chatWithItem, isPhone, openActivity, openChat, refuse, row, size, TYPED, typeInItem } from '../support/activityItems';
import { loginByUrl } from '../support/corsia';
import { openFilesButton } from '../support/documentBar';
import { serverText } from '../support/documentOpen';
import { enterDocumentEdit } from '../support/documentReading';
import { settled } from '../support/reviewFixtures';

test.use({ seedPerTest: true });

test.afterEach(allowSaves);

/** Holds back each save, and what follows it for the same document, as a slow server would. */
async function slowSaves(page: Page) {
	const state = { slow: false, held: [] as (() => void)[], release() {}, drop() {} };
	const documentOf = (payload: string | Buffer) => { try { return String(JSON.parse(String(payload)).artifact_id ?? ''); } catch { return ''; } };
	await page.routeWebSocket((url) => url.pathname === '/ws', (client) => {
		const server = client.connectToServer();
		let slow = '';
		state.release = () => { state.slow = false; slow = ''; for (const send of state.held.splice(0)) send(); };
		state.drop = () => { state.slow = false; state.held.length = 0; void client.close(); void server.close(); };
		client.onMessage((payload) => {
			if (state.slow && String(payload).includes('"doc_flush"')) slow = documentOf(payload);
			if (slow && documentOf(payload) === slow) state.held.push(() => server.send(payload));
			else server.send(payload);
		});
		server.onMessage((payload) => client.send(payload));
	});
	return state;
}

for (const how of ['refused', 'dropped'] as const) test(`a save ${how} late leaves the person typing where they are, and keeps the item’s text`, async ({ page, request }) => {
	page.setDefaultTimeout(15_000);
	await page.setViewportSize(size());
	const saves = await slowSaves(page);
	const { title, own, item } = await chatWithItem(page, request, 'victor');
	await loginByUrl(page);
	await openActivity(page);
	await row(page, 'Check victor').click();
	await expect(page.locator('.pane-col .cm-content')).toContainText(item.body);
	if (how === 'refused') refuse(item, true);
	saves.slow = true;
	await typeInItem(page, item.body);
	await openChat(page, title);
	const text = page.locator('.leaf-col .cm-content');
	await expect(text).toContainText(own.body);
	await settled(page);
	if (isPhone()) await enterDocumentEdit(page);
	await text.locator('.cm-line').filter({ hasText: own.body }).first().click();
	await page.keyboard.press('End');
	expect(saves.held.length, 'the item’s save is still under way').toBeGreaterThan(0);

	const words = Array.from({ length: 40 }, (_, i) => `k${i}`).join(' ');
	await page.keyboard.type(` ${words.slice(0, 40)}`, { delay: 40 });
	if (how === 'refused') saves.release(); else saves.drop();
	await page.keyboard.type(words.slice(40), { delay: 60 });

	await expect(text, 'every key went where they were typing').toContainText(words);
	await expect.poll(() => serverText(request, own)).toContain(words);
	// The save failed either way, so the item's tab stays in the chat, behind the file they are typing in.
	const tabs = page.locator('.leaf-col .tab-wrap');
	if (isPhone()) await expect(openFilesButton(page, 2)).toBeVisible();
	else await expect(tabs).toHaveCount(2);
	if (how === 'dropped') await expect.poll(() => serverText(request, item)).toContain(TYPED.trim());
	expect(await serverText(request, item)).not.toContain('k1');
	if (how === 'refused' && !isPhone()) {
		await tabs.last().getByRole('tab').click();
		await expect(text, 'what was typed is still in the item’s document').toContainText(TYPED.trim());
	}
});
