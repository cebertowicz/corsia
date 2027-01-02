import type { Locator, Page } from '@playwright/test';
import { test, expect } from '../support/test';
import { allowSaves, backToList, chatWithItem, isPhone, openActivity, openChat, refuse, row, size, TYPED, typeInItem } from '../support/activityItems';
import { loginByUrl } from '../support/corsia';
import { openFilesButton } from '../support/documentBar';
import { serverText } from '../support/documentOpen';
import { enterDocumentEdit } from '../support/documentReading';
import { settled } from '../support/reviewFixtures';

test.use({ seedPerTest: true });

test.afterEach(allowSaves);

const frame = async (page: Page, name: string) => {
	if (process.env.ACTIVITY_OUT) await page.screenshot({ path: `${process.env.ACTIVITY_OUT}/unsaved-${name}-${size().width}.png`, animations: 'disabled' });
};

/** The tab's whole name and its close button are inside the tab row, clear of the fade at an end that has more to scroll to. */
const expectReadable = (tab: Locator) => expect.poll(() => tab.evaluate((el) => {
	const row = el.closest('.tabs')!;
	const box = row.getBoundingClientRect();
	const probe = row.appendChild(document.createElement('i'));
	probe.style.cssText = 'position: absolute; width: var(--edge)';
	const fade = probe.getBoundingClientRect().width;
	probe.remove();
	const start = box.left + (row.classList.contains('start-hidden') ? fade : 0);
	const end = box.right - (row.classList.contains('end-hidden') ? fade : 0);
	const short = [start - el.querySelector('.tab-title')!.getBoundingClientRect().left, el.querySelector('.tab-close')!.getBoundingClientRect().right - end];
	return fade > 0 && short.every((by) => by <= 0.5) ? 'readable' : `fade ${fade}, short by ${short.map(Math.round).join(' and ')}`;
})).toBe('readable');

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

/** Lists each save the page sends for a document, with whether the server refused it. Call before the page connects. */
function watchSaves(page: Page) {
	const sent: { artifactId: string; request: string; refused?: boolean }[] = [];
	const read = (payload: string | Buffer, types: string[]) => {
		if (!types.some((type) => String(payload).includes(`"${type}"`))) return null;
		const frame = JSON.parse(String(payload));
		return types.includes(frame.type) ? frame : null;
	};
	page.on('websocket', (socket) => {
		socket.on('framesent', ({ payload }) => {
			const save = read(payload, ['doc_flush']);
			if (save) sent.push({ artifactId: save.artifact_id, request: save.request_id });
		});
		socket.on('framereceived', ({ payload }) => {
			const answer = read(payload, ['doc_saved', 'doc_error']);
			const save = answer && sent.find(({ request }) => request === answer.request_id);
			if (save) save.refused = answer.type === 'doc_error' && answer.kind === 'refused';
		});
	});
	return (artifactId: string) => sent.filter((save) => save.artifactId === artifactId);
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

for (const names of ['short', 'long'] as const) test(`a document whose save was refused is found and saved again from the next item, ${names} names`, async ({ page, request }) => {
	page.setDefaultTimeout(15_000);
	await page.setViewportSize(size());
	const { item: left } = await chatWithItem(page, request, 'walter', names === 'short');
	const { own, item: next } = await chatWithItem(page, request, 'yolanda', names === 'short');
	const saves = watchSaves(page);
	await loginByUrl(page);
	await openActivity(page);
	await row(page, 'Check walter').click();
	await expect(page.locator('.pane-col .cm-content')).toContainText(left.body);
	refuse(left, true);
	await typeInItem(page, left.body);
	await backToList(page);
	await row(page, 'Check yolanda').click();

	// The next item is in front, with its chat's own file, and the one that couldn't be saved is listed just before the item.
	const text = page.locator('.pane-col .cm-content');
	const tabs = page.locator('.pane-col .strip');
	const files = page.getByRole('dialog', { name: 'Open side panel items' });
	const close = (doc: typeof left) => page.getByRole('button', { name: `Close ${doc.name.split('/').pop()}` });
	const listed = (doc: typeof left) => (isPhone() ? files.locator('.sheet-row') : tabs.locator('.tab-wrap')).filter({ has: close(doc) });
	const pick = (doc: typeof left) => listed(doc).locator(isPhone() ? '.sheet-pick' : '[role="tab"]').click();
	if (isPhone()) await openFilesButton(page, 3).click();
	await expect(listed(left)).toBeVisible();
	await expect(listed(next)).toBeVisible();
	if (isPhone()) await expect(files.locator('.sheet-row.active')).toContainText('yolanda');
	else {
		await expect(tabs.getByRole('tab', { selected: true })).toContainText('yolanda');
		const order = await tabs.locator('.tab-close').evaluateAll((all) => all.map((one) => one.getAttribute('aria-label')));
		expect(order).toEqual([own, left, next].map((doc) => `Close ${doc.name.split('/').pop()}`));
		await expect(listed(next)).toBeInViewport({ ratio: 0.99 });
		// Two long names don't fit side by side.
		if (names === 'short') await expectReadable(listed(left));
	}
	await expect(text).toContainText(next.body);
	await frame(page, `${names}-listed`);

	// A file has one save under way at a time, so opening it before this one is answered would send no save of its own.
	await expect.poll(() => saves(left.artifactId).at(-1)?.refused, 'the save made on leaving it was refused').toBe(true);
	const before = saves(left.artifactId).length;
	await pick(left);
	await expect(text, 'what was typed is still there').toContainText(TYPED.trim());
	const retry = page.locator('.pane-col').getByRole('button', { name: 'Retry', exact: true });
	await expect(retry).toBeVisible();
	await frame(page, `${names}-picked`);

	// Opening the file tries its save again by itself. Once that one is refused too, only the press can save it.
	await expect.poll(() => saves(left.artifactId).slice(before).at(-1)?.refused, 'opening it tried the save again, and that was refused').toBe(true);
	refuse(left, false);
	await retry.click();
	await expect(retry).toBeHidden();
	await expect.poll(() => serverText(request, left)).toContain(TYPED.trim());

	// Saved, it leaves the list as soon as the person is back on the item.
	if (isPhone()) {
		await openFilesButton(page, 3).click();
		await pick(next);
		await expect(openFilesButton(page, 2)).toBeVisible();
	} else {
		await pick(next);
		await expect(listed(left)).toHaveCount(0);
	}
	await expect(text).toContainText(next.body);
	await frame(page, `${names}-saved`);
});

test('a save refused after the next item is drawn lists its document without moving the item out of view', async ({ page, request }) => {
	test.skip(isPhone(), 'a phone lists the open files in a sheet');
	page.setDefaultTimeout(15_000);
	await page.setViewportSize(size());
	const saves = await slowSaves(page);
	const { item: left } = await chatWithItem(page, request, 'walter', true);
	const { item: next } = await chatWithItem(page, request, 'yolanda', true);
	await loginByUrl(page);
	await openActivity(page);
	await row(page, 'Check walter').click();
	await expect(page.locator('.pane-col .cm-content')).toContainText(left.body);
	refuse(left, true);
	saves.slow = true;
	await typeInItem(page, left.body);
	await row(page, 'Check yolanda').click();
	await expect(page.locator('.pane-col .cm-content')).toContainText(next.body);
	await settled(page);
	const tab = (doc: typeof left) => page.locator('.pane-col .strip .tab-wrap').filter({ has: page.getByRole('button', { name: `Close ${doc.name.split('/').pop()}` }) });
	await expect(tab(left)).toHaveCount(0);
	await frame(page, 'late-before');
	expect(saves.held.length, 'the save is still under way').toBeGreaterThan(0);

	// Where the item's tab is drawn, frame by frame, while the other arrives.
	await tab(next).evaluate((el) => {
		const seen: number[] = [];
		(window as unknown as { drawnAt: number[] }).drawnAt = seen;
		const note = () => { const x = Math.round(el.getBoundingClientRect().left); if (seen.at(-1) !== x) seen.push(x); requestAnimationFrame(note); };
		note();
	});
	saves.release();
	await expectReadable(tab(left));
	await expect(tab(next)).toBeInViewport({ ratio: 0.99 });
	await settled(page);
	const drawnAt = await page.evaluate(() => (window as unknown as { drawnAt: number[] }).drawnAt);
	console.log(`item tab drawn at x: ${drawnAt.join(', ')}`);
	expect(drawnAt.length, 'it is put in its place at once, not slid there').toBeLessThanOrEqual(2);
	await frame(page, 'late-after');
});
