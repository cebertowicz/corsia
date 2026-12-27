import path from 'node:path';
import type { Page } from '@playwright/test';
import { test, expect } from '../support/test';
import { allowSaves, backToList, chatWithItem, isPhone, line, nextItem, openActivity, openChat, refuse, row, size, TYPED, typeInItem } from '../support/activityItems';
import { loginByUrl } from '../support/corsia';
import { backToChat, openFilesButton } from '../support/documentBar';
import { serverText } from '../support/documentOpen';
import { enterDocumentEdit } from '../support/documentReading';
import { settled } from '../support/reviewFixtures';

test.use({ seedPerTest: true, colorScheme: 'light' });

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

/** From a chat showing a document, back to Activity. */
async function leaveForActivity(page: Page) {
	if (isPhone()) await backToChat(page).click();
	await openActivity(page);
}

/** Counts each time the line comes from now on, however briefly. */
async function watchLine(page: Page) {
	await expect(page.locator('.status-notices .notice.unsaved')).toHaveCount(0);
	await page.evaluate(() => {
		document.body.dataset.linesSeen = '0';
		new MutationObserver((records) => {
			const came = records.flatMap(({ addedNodes }) => [...addedNodes])
				.filter((node) => node instanceof Element && (node.matches('.notice.unsaved') || node.querySelector('.notice.unsaved')));
			document.body.dataset.linesSeen = String(Number(document.body.dataset.linesSeen) + came.length);
		}).observe(document.body, { childList: true, subtree: true });
	});
	return () => page.evaluate(() => document.body.dataset.linesSeen);
}

async function shot(page: Page, name: string) {
	await page.screenshot({ path: path.join(process.env.ACTIVITY_OUT ?? test.info().outputDir, `${name}-${size().width}.png`), animations: 'disabled' });
}

test('a document that didn’t save is named until it is saved, and Open leads to it', async ({ page, request }) => {
	test.setTimeout(90_000);
	page.setDefaultTimeout(15_000);
	await page.setViewportSize(size());
	const { item } = await chatWithItem(page, request, 'uniform');
	const next = await nextItem(page, request, 'next');
	const last = await nextItem(page, request, 'last');
	await loginByUrl(page);
	await openActivity(page);
	await row(page, 'Check uniform').click();
	refuse(item, true);
	await typeInItem(page, item.body);
	await expect(line(page), 'its own save bar says it while it is on screen').toHaveCount(0);
	await backToList(page);
	await row(page, 'Check next').click();
	await expect(page.locator('.pane-col .cm-content')).toContainText(next.body);
	await expect(line(page)).toContainText('Couldn’t save');
	await shot(page, 'failed-next-item');

	// Nothing the person does elsewhere takes it away, an ordinary notice included.
	await backToList(page);
	await page.getByRole('tabpanel', { name: /Your tasks/ }).getByRole('button', { name: 'Set aside Check next' }).click();
	await page.getByRole('menuitem', { name: /^Later/ }).click();
	await row(page, 'Check last').click();
	await expect(page.locator('.pane-col .cm-content')).toContainText(last.body);
	await page.waitForTimeout(9000);
	await expect(line(page)).toBeVisible();

	await line(page).getByRole('button', { name: 'Open' }).click();
	await expect(page.locator('.leaf-col .cm-content')).toContainText(TYPED.trim());
	await expect(line(page), 'the document is on screen').toHaveCount(0);
	await shot(page, 'failed-opened');
	// At a desk Activity shows its first item, which is this document, so the line never comes on the way there.
	const lines = await watchLine(page);
	await leaveForActivity(page);
	if (!isPhone()) {
		await expect(page.locator('.pane-col .cm-content')).toContainText(TYPED.trim());
		await page.waitForTimeout(1500);
		expect(await lines(), 'times the line came').toBe('0');
	}
	const elsewhere = async () => {
		await row(page, 'Check last').click();
		await expect(page.locator('.pane-col .cm-content')).toContainText(last.body);
	};
	await elsewhere();
	await expect(line(page), 'left still unsaved').toBeVisible();

	// The server has stopped trying by itself by now, so the line stays until the person's Retry saves it.
	await line(page).getByRole('button', { name: 'Open' }).click();
	const retry = page.locator('.leaf-col').getByRole('button', { name: 'Retry', exact: true });
	await expect(retry).toBeVisible();
	refuse(item, false);
	await retry.click();
	await expect.poll(() => serverText(request, item)).toContain(TYPED.trim());
	await expect(retry).toHaveCount(0);
	await leaveForActivity(page);
	await elsewhere();
	await page.waitForTimeout(1500);
	await expect(line(page), 'saved').toHaveCount(0);
});

test('with a long name, and with several, the line stays one row clear of the answers', async ({ page, request }) => {
	page.setDefaultTimeout(15_000);
	await page.setViewportSize(size());
	const { item } = await chatWithItem(page, request, 'spring-volunteer-weekend-parking-and-shuttle-arrangements');
	const second = await chatWithItem(page, request, 'tango');
	const next = await nextItem(page, request, 'next');
	await loginByUrl(page);
	await openActivity(page);
	const answersAreClear = async () => {
		await settled(page);
		expect((await line(page).locator('.notice-text').boundingBox())!.height, 'one row').toBeLessThan(30);
		for (const name of ['Send back', 'Approve']) {
			const button = page.locator('.pane-col').getByRole('button', { name, exact: true });
			await expect(button).toBeVisible();
			expect(await button.evaluate((node) => {
				const { left, right, top, bottom } = node.getBoundingClientRect();
				return [left + 3, (left + right) / 2, right - 3].every((x) => node.contains(document.elementFromPoint(x, (top + bottom) / 2)));
			}), `${name} takes a press anywhere on it`).toBe(true);
		}
	};
	for (const [doc, name] of [[item, 'Check spring'], [second.item, 'Check tango']] as const) {
		await row(page, name).click();
		refuse(doc, true);
		await typeInItem(page, doc.body);
		await backToList(page);
		await row(page, 'Check next').click();
		await expect(page.locator('.pane-col .cm-content')).toContainText(next.body);
		await expect(line(page)).toContainText(doc === item ? 'Couldn’t save' : 'Couldn’t save 2 documents');
		await answersAreClear();
		for (const colorScheme of ['dark', 'light'] as const) {
			await page.emulateMedia({ colorScheme });
			await shot(page, `failed-${doc === item ? 'long' : 'several'}-${colorScheme}`);
		}
		if (doc === item) await backToList(page);
	}
	await openChat(page, second.title);
	await expect(page.locator('.leaf-col .cm-content')).toContainText(second.own.body);
	await expect(line(page)).toContainText('Couldn’t save 2 documents');
	await shot(page, 'failed-chat');

	// From the keyboard, Open shows the longest-waiting one. The line then names the other, and more Enters do nothing.
	const open = line(page).getByRole('button', { name: 'Open' });
	await expect(open).toBeEnabled();
	await page.keyboard.press('Shift');
	await open.focus();
	await page.keyboard.press('Enter');
	const text = page.locator('.leaf-col .cm-content');
	// Its line wraps, so the text typed at the row's end is inside it.
	await expect(text).toContainText(/Only in spring.* Typed on the way out\./);
	await expect(line(page)).toContainText('tango');
	const shown = await text.innerText();
	await page.keyboard.press('Enter');
	await expect(open).toBeEnabled();
	await page.keyboard.press('Enter');
	await settled(page);
	expect(await text.innerText(), 'the same document, unchanged').toBe(shown);
	await expect(line(page)).toContainText('tango');
});

for (const how of ['refused', 'dropped'] as const) test(`a save ${how} late leaves the person typing where they are`, async ({ page, request }) => {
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
	if (how === 'refused') await expect(line(page)).toContainText('Couldn’t save');

	await expect(text, 'every key went where they were typing').toContainText(words);
	await expect.poll(() => serverText(request, own)).toContain(words);
	// The save failed either way, so the item's tab stays in the chat, behind the file they are typing in.
	if (isPhone()) await expect(openFilesButton(page, 2)).toBeVisible();
	else await expect(page.locator('.leaf-col .tab-wrap')).toHaveCount(2);
	await shot(page, `late-${how}`);
	if (how === 'dropped') await expect.poll(() => serverText(request, item)).toContain(TYPED.trim());
	expect(await serverText(request, item)).not.toContain('k1');
});
