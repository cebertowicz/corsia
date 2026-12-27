/**
 * The person comments on a task or a decision in Activity by selecting its words, and its agent answers there.
 *
 * What is real: the disposable mock backend, the plan service that raises the items, the comment's admission and
 * delivery, the agent's turn (its words are the mock provider's) and every read. Selections are made with the mouse or a
 * finger, never through the Selection API, because what a press does to an option is part of what is proved. The one
 * thing handed to the page is the notice that a plan changed, since the rewording is written by another process.
 * Frames go to ITEM_COMMENTS_OUT; without it nothing is written.
 */
import { execFileSync } from 'node:child_process';
import path from 'node:path';
import type { APIRequestContext, Locator, Page } from '@playwright/test';
import { expect, test } from '../support/test';
import { chatComposer, createThread, openAppPastLanding, sendButton, sidebarThread, waitForWsConnected } from '../support/corsia';
import { seedMockResponses } from '../support/mock';
import { commentEditor } from '../support/chatComments';
import { waitForPanelsToSettle } from '../support/sidebar';

const OUT = process.env.ITEM_COMMENTS_OUT;
const AGENT = 'Household accounts';
const TASK = 'Order the new bank card';
const TASK_TEXT = 'The bank only takes this order from you. When its page asks for it, enter the code the bank sends to your own phone, and tell me which address the card should go to. Already tried: ordering it from here.';
const ONE = 'Which account should hold the savings?';
const ANY = 'Which bills should move first?';
const option = (id: string, label: string, detail: string) => ({ id, label, detail });
const decision = (title: string, pick: 'one' | 'any') => ({
	title, pick, context: 'The savings move at the end of the month.', tradeoff: 'A new account pays more but takes a week to open.',
	recommendation: pick === 'one' ? 'A' : ['A'], rationale: 'It keeps every standing payment working.', other_enabled: true,
	options: [
		option('A', 'Keep the joint account', 'Nothing changes for the standing payments.'),
		option('B', 'Open a savings account', 'Pays more, and takes a week to open.'),
	],
});

// A headless browser hides scrollbars; the app's take room, which is what can move the text.
test.use({ seedPerTest: true, launchOptions: { ignoreDefaultArgs: ['--hide-scrollbars'] } });
test.beforeEach(({}, info) => {
	test.skip(process.env.CORSIA_E2E_MOCK !== '1', 'needs the disposable mock instance');
	test.skip(info.project.name.endsWith('mobile'), 'the phone tests here set their own screen, so the desktop project runs them');
	test.setTimeout(180_000);
});

function items(verb: 'raise' | 'reword', thread: string, payload: unknown): Record<string, string> {
	const { CORSIA_E2E_BACKEND_PYTHON: python, CORSIA_E2E_WORKSPACE: workspace, CORSIA_E2E_STATE_DIR: state } = process.env;
	if (!python || !workspace || !state) throw new Error('requires the disposable e2e-local environment');
	return JSON.parse(execFileSync(python, [path.resolve('e2e/support/activity-items.py'), verb, thread, JSON.stringify(payload)], {
		cwd: path.resolve('..', 'backend'), encoding: 'utf8', timeout: 30_000,
		env: { ...process.env, PYTHONPATH: path.resolve('..', 'backend'), CORSIA_WORKSPACE: workspace, CORSIA_STATE_DIR: state, CORSIA_TEST_MODE: '1', CORSIA_ANALYTICS_DISABLE: '1' },
	}).trim().split('\n').at(-1)!);
}

const phone = (page: Page) => (page.viewportSize()?.width ?? 0) <= 768;
const row = (page: Page, title: string) => page.locator('[data-activity-row]').filter({ hasText: title });
const body = (page: Page) => page.locator('[data-comment-body]');
const mark = (page: Page, words: string) => body(page).locator('[data-comment-ids]').filter({ hasText: words });
const commentButton = (page: Page) => page.locator('.sel-comment');

async function start(page: Page, request: APIRequestContext, decisions: Record<string, unknown> = { one: decision(ONE, 'one'), any: decision(ANY, 'any') }): Promise<{ thread: string; keys: Record<string, string> }> {
	const thread = await createThread(request, AGENT);
	const keys = items('raise', thread, { tasks: { task: { title: TASK, description: TASK_TEXT } }, decisions });
	await openAppPastLanding(page);
	return { thread, keys };
}
async function openActivity(page: Page) {
	if (phone(page)) await page.getByRole('button', { name: 'Toggle sidebar' }).click();
	await page.getByRole('navigation', { name: 'Global' }).getByRole('button', { name: 'Activity' }).click();
	await expect(row(page, TASK)).toBeVisible();
}
async function openItem(page: Page, title: string) {
	await row(page, title).click();
	await expect(body(page).getByRole('heading', { name: title })).toBeVisible();
	await page.waitForTimeout(300);
}
/** Where words are on screen: the middle of their first and last letters. */
async function place(page: Page, words: string): Promise<{ from: { x: number; y: number }; to: { x: number; y: number }; mid: { x: number; y: number } }> {
	return body(page).evaluate((root, text) => {
		const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
		for (let node = walker.nextNode() as Text | null; node; node = walker.nextNode() as Text | null) {
			const at = node.data.indexOf(text);
			if (at < 0) continue;
			node.parentElement!.scrollIntoView({ block: 'center' });
			const range = document.createRange();
			const box = (from: number, to: number) => { range.setStart(node!, from); range.setEnd(node!, to); return range.getBoundingClientRect(); };
			const first = box(at, at + 1), last = box(at + text.length - 1, at + text.length);
			return {
				from: { x: first.left + 0.5, y: first.top + first.height / 2 }, to: { x: last.right - 0.5, y: last.top + last.height / 2 },
				mid: { x: first.left + first.width / 2 + 2, y: first.top + first.height / 2 },
			};
		}
		throw new Error(`not on screen: ${text}`);
	}, words);
}
async function drag(page: Page, words: string) {
	const { from, to } = await place(page, words);
	await page.mouse.move(from.x, from.y); await page.mouse.down();
	await page.mouse.move((from.x + to.x) / 2, (from.y + to.y) / 2, { steps: 6 }); await page.mouse.move(to.x, to.y, { steps: 6 });
	await page.mouse.up();
}
/** A finger held on a word, as the browser's own gesture recognizer sees it. */
async function hold(page: Page, words: string) {
	const { mid } = await place(page, words);
	const client = await page.context().newCDPSession(page);
	await client.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [mid] });
	await page.waitForTimeout(900);
	await client.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
}
const selected = (page: Page) => page.evaluate(() => getSelection()?.toString() ?? '');
const clearSelection = (page: Page) => page.evaluate(() => getSelection()?.removeAllRanges());
const chosen = (page: Page) => body(page).locator('input').evaluateAll((all) => (all as HTMLInputElement[]).map((input) => input.checked));

async function writeComment(page: Page, words: string, text: string) {
	await drag(page, words);
	await expect(commentButton(page)).toBeVisible();
	await commentButton(page).click();
	await commentEditor(page).fill(text);
}
async function sendComment(page: Page) {
	await page.getByRole('dialog').getByRole('button', { name: 'Comment', exact: true }).click();
	await expect(commentEditor(page)).toHaveCount(0);
}
async function comment(page: Page, words: string, text: string) { await writeComment(page, words, text); await sendComment(page); await expect(mark(page, words)).toBeVisible(); }
/** The agent answers with post_update, the only place a comment's answer comes from, then ends its turn. */
const answerWith = (request: APIRequestContext, thread: string, text: string) => seedMockResponses(request, [
	{ content: '', tool_calls: [{ id: 'update-1', name: 'post_update', arguments: JSON.stringify({ text }) }], finish_reason: 'tool_calls', match_thread: thread },
	{ content: 'Done.', match_thread: thread },
]);
async function shot(page: Page, name: string) {
	if (!OUT) return;
	await page.addStyleTag({ content: '.version-overlay { display: none !important; }' });
	await page.waitForTimeout(400);
	await page.screenshot({ path: path.join(OUT, `${name}.png`), animations: 'disabled' });
}

/** The band says what was answered, and nothing asks any more. */
async function expectAnswered(page: Page) {
	await expect(page.getByRole('region', { name: 'Decision answered' })).toContainText('Answered: Keep the joint account.');
	await expect(page.getByText('Waiting for your answer')).toHaveCount(0);
}
/** The box being written in covers none of the words it is about. */
async function expectWordsUncovered(page: Page) {
	await expect.poll(async () => {
		const words = await boxOf(body(page).locator('.cm-comment-pending').first()), box = await boxOf(page.getByRole('dialog').filter({ has: commentEditor(page) }));
		return Math.max(box.y - (words.y + words.height), words.y - (box.y + box.height));
	}).toBeGreaterThanOrEqual(0);
}
const THREADS = '**/api/threads/*/chat-comment-threads*';
const UNREAD = 'Couldn’t load comments. Check the connection and retry.';
/** The item's own column, its cards, and the text it stands beside. */
const pane = (page: Page) => page.locator('[data-notice-scroll]').filter({ has: page.locator('[data-comment-body]') });
const column = (page: Page) => page.locator('[data-notice-scroll] > .chat-margin');
const card = (page: Page, words: string) => column(page).locator('[data-margin-card]').filter({ hasText: words });
const boxOf = async (at: Locator) => { const box = await at.boundingBox(); expect(box).not.toBeNull(); return box!; };
const wide = async (page: Page) => {
	await page.setViewportSize({ width: 1920, height: 1000 });
	await openActivity(page);
	await page.getByRole('button', { name: 'Toggle sidebar', exact: true }).click();
	await page.getByRole('button', { name: 'Toggle panel', exact: true }).click();
	await waitForPanelsToSettle(page);
};
/** A picked card's whole box is above the docked control, on screen. */
async function expectClearOfBand(page: Page, words: string) {
	await expect.poll(async () => {
		const at = await boxOf(card(page, words)), band = await boxOf(page.locator('[data-ask-card]'));
		return Math.round(band.y - (at.y + at.height));
	}).toBeGreaterThanOrEqual(0);
}

test('a comment on a task is answered in its thread, and shows on the row until it is read', async ({ page, request }) => {
	const { thread } = await start(page, request);
	await answerWith(request, thread, '[c2.1] Any address you like: tell me here.');
	await openActivity(page); await openItem(page, TASK);
	await comment(page, 'which address the card should go to', 'The home address.');
	await expect(row(page, TASK)).toContainText('1 unread reply', { timeout: 30_000 });
	await expect(mark(page, 'which address')).toHaveAttribute('data-unread', /.*/);
	// The task is as it was: a comment closes nothing.
	await expect(page.getByRole('button', { name: 'Done', exact: true })).toBeEnabled();
	await mark(page, 'which address').click();
	const opened = page.getByRole('dialog');
	await expect(opened).toContainText('The home address.');
	await expect(opened).toContainText('Any address you like: tell me here.');
	await expect(row(page, TASK)).not.toContainText('unread reply');
	await page.keyboard.press('Escape');
	// Neither the comment nor its answer is a message in the agent's chat.
	await sidebarThread(page, AGENT).click(); await waitForWsConnected(page);
	await expect(page.locator('.messages')).not.toContainText('Any address you like');
	await expect(page.locator('.messages')).not.toContainText('The home address.');
});

test('an answer still unread when the task closes is in Notifications until it is read', async ({ page, request }) => {
	const { thread } = await start(page, request);
	await answerWith(request, thread, '[c2.1] It arrives within a week.');
	await openActivity(page); await openItem(page, TASK);
	await comment(page, 'your own phone', 'When does it arrive?');
	await expect(row(page, TASK)).toContainText('1 unread reply', { timeout: 30_000 });
	await page.getByRole('button', { name: 'Done', exact: true }).click();
	await expect(row(page, TASK)).toHaveCount(0);
	await page.getByRole('tab', { name: /Notifications/ }).click();
	await expect(row(page, TASK)).toContainText('1 unread reply');
	await openItem(page, TASK);
	for (const name of ['Done', 'Won’t do']) await expect(page.getByRole('button', { name, exact: true })).toHaveCount(0);
	await shot(page, 'closed-item');
	await mark(page, 'your own phone').click();
	await expect(page.getByRole('dialog')).toContainText('It arrives within a week.');
	await expect(row(page, TASK)).toContainText('All replies read');
	await page.reload(); await openActivity(page).catch(() => {});
	await expect(page.getByRole('tab', { name: /Notifications/ })).not.toHaveAccessibleName(/1/);
});

for (const [title, pick] of [[ONE, 'one'], [ANY, 'any']] as const) {
	test(`selecting an option’s words never chooses it: pick ${pick}`, async ({ page, request }) => {
		await start(page, request); await openActivity(page); await openItem(page, title);
		const words = 'joint account';
		const gestures: [string, () => Promise<void>][] = [
			['drag', () => drag(page, words)],
			['double-click', async () => { const { mid } = await place(page, words); await page.mouse.dblclick(mid.x, mid.y); }],
			['triple-click', async () => { const { mid } = await place(page, words); await page.mouse.click(mid.x, mid.y, { clickCount: 3 }); }],
		];
		for (const before of ['nothing chosen', 'the other one chosen']) {
			if (before !== 'nothing chosen') { await body(page).locator('input').nth(1).click(); expect((await chosen(page))[1]).toBe(true); }
			const state = await chosen(page);
			for (const [name, gesture] of gestures) {
				await gesture();
				expect(await selected(page), `${name} selects`).not.toBe('');
				await page.waitForTimeout(350);
				expect.soft(await chosen(page), `${name}, ${before}`).toEqual(state);
				await clearSelection(page); await page.waitForTimeout(600);
			}
			// The saved draft is what it was too: leaving and coming back reads it.
			await row(page, TASK).click(); await openItem(page, title);
			expect.soft(await chosen(page), `saved draft, ${before}`).toEqual(state);
		}
		// Words that carry a comment open its thread and choose nothing.
		await comment(page, words, 'Whose name is on it?');
		const state = await chosen(page);
		await mark(page, words).click();
		await expect(page.getByRole('dialog')).toContainText('Whose name is on it?');
		expect(await chosen(page)).toEqual(state);
		await page.keyboard.press('Escape'); await clearSelection(page); await page.waitForTimeout(600);
		// A plain click on its other words still chooses it, and so do the keys.
		const { mid } = await place(page, 'Nothing changes'); await page.mouse.click(mid.x, mid.y);
		expect((await chosen(page))[0]).toBe(true);
		if (pick === 'one') { await body(page).locator('input').first().focus(); await page.keyboard.press('ArrowDown'); expect((await chosen(page))[1]).toBe(true); }
		else { await body(page).locator('input').first().focus(); await page.keyboard.press('Space'); expect((await chosen(page))[0]).toBe(false); }
	});
}

test('keys typed in the comment box stay in it', async ({ page, request }) => {
	await start(page, request); await openActivity(page); await openItem(page, ONE);
	await writeComment(page, 'joint account', 'a');
	const state = await chosen(page), open = await row(page, ONE).getAttribute('aria-current');
	for (const key of ['ArrowDown', 'ArrowUp', 'Space', 'j', 'k', 'Delete']) await page.keyboard.press(key);
	expect(await chosen(page)).toEqual(state);
	expect(await row(page, ONE).getAttribute('aria-current')).toBe(open);
	await expect(commentEditor(page)).toBeFocused();
});

test('a reworded task shows exactly its new words, and the comment stays on its own or goes under the text', async ({ page, request }) => {
	const { thread, keys } = await start(page, request);
	await openActivity(page); await openItem(page, TASK);
	await comment(page, 'enter the code', 'Which code?');
	const reword = async (description: string) => {
		items('reword', thread, { key: keys.task, description });
		await page.evaluate(async () => { const { emit } = await import('/src/lib/ws/events.ts' as string); emit('plans_changed', { plans: [] }); });
		await expect.poll(() => body(page).locator('.body').evaluate((node) => (node as HTMLElement).innerText), { message: 'exactly the new words' }).toBe(description);
	};
	await reword(`One step is left. ${TASK_TEXT}`);
	await expect(mark(page, 'enter the code')).toHaveText('enter the code');
	await reword('The card is ordered already. Nothing is left to type: only tell me the address for it. Already tried: the bank’s app.');
	await expect(body(page).locator('[data-comment-ids]')).toHaveCount(0);
	const under = page.locator('[data-comment-row]').filter({ hasText: 'Which code?' });
	await expect(under).toContainText('This text can’t be highlighted in the task.');
});

test('a comment not sent yet survives a reload, and answering the decision keeps the pane for it', async ({ page, request }) => {
	await start(page, request); await openActivity(page); await openItem(page, ONE);
	await writeComment(page, 'takes a week to open', 'Can it be faster?');
	await page.reload(); await openActivity(page); await openItem(page, ONE);
	if (await commentEditor(page).count() === 0) await mark(page, 'takes a week').or(body(page).locator('.cm-comment-pending')).first().click();
	await expect(commentEditor(page)).toHaveValue('Can it be faster?');
	const answer = page.getByRole('button', { name: 'Answer', exact: true });
	await body(page).locator('input').first().dispatchEvent('click');
	await answer.dispatchEvent('click');
	await expectAnswered(page);
	await expect(body(page).getByRole('heading', { name: ONE })).toBeVisible();
	await expect(commentEditor(page)).toHaveValue('Can it be faster?');
	await expectWordsUncovered(page);
	await sendComment(page);
	await expect(mark(page, 'takes a week to open')).toBeVisible();
	await expectAnswered(page);
	// With nothing written, answering the next one moves on.
	await openItem(page, ANY);
	await body(page).locator('input').first().click(); await answer.click();
	await expect(body(page).getByRole('heading', { name: ANY })).toHaveCount(0);
});

test('a decision open beside its own agent’s chat: each selection stays on its own side', async ({ page, request }) => {
	const { thread } = await start(page, request, { one: decision(ONE, 'one') });
	await answerWith(request, thread, 'The bank answers within a working day.');
	await sidebarThread(page, AGENT).click(); await waitForWsConnected(page);
	await chatComposer(page).fill('How long does the bank take?');
	await sendButton(page).click();
	const message = page.locator('.messages .message').filter({ hasText: 'The bank answers within a working day.' });
	await expect(message).toBeVisible({ timeout: 30_000 });
	// The plan names a decision once the app has read the queue, and until then counts it; either opens it here.
	await page.locator('[data-decision-row], [data-decision-count]').first().click();
	await expect(page.getByRole('tab', { name: ONE })).toBeVisible();
	await expect(body(page)).toBeVisible();
	await page.waitForTimeout(600);
	await comment(page, 'joint account', 'Whose name is on it?');
	await expect(message.locator('.cm-comment-anchor')).toHaveCount(0);
	const highlight = mark(page, 'joint account');
	await highlight.focus(); await page.keyboard.press('Enter');
	await expect(page.getByRole('dialog').filter({ hasText: 'Whose name is on it?' })).toHaveCount(1);
	await page.keyboard.press('Escape'); await clearSelection(page);
	const text = message.getByText('The bank answers within a working day.'), box = (await text.boundingBox())!;
	await page.mouse.dblclick(box.x + 40, box.y + box.height / 2);
	await expect(commentButton(page)).toHaveCount(1);
	await commentButton(page).click();
	await commentEditor(page).fill('Which bank?'); await sendComment(page);
	await expect(message.locator('.cm-comment-anchor')).toHaveCount(1);
	await expect(body(page).locator('[data-comment-ids]')).toHaveCount(1);
});

test('a task closed with a comment half written asks nothing more, and the comment still sends', async ({ page, request }) => {
	await start(page, request); await openActivity(page); await openItem(page, TASK);
	await writeComment(page, 'your own phone', 'Which phone?');
	await page.getByRole('button', { name: 'Done', exact: true }).dispatchEvent('click');
	await expect(page.getByText('No longer waiting on you.')).toBeVisible();
	await expect(page.getByText('A step only you can do')).toHaveCount(0);
	await expect(page.getByRole('button', { name: 'Done', exact: true })).toHaveCount(0);
	await expect(commentEditor(page)).toHaveValue('Which phone?');
	await expectWordsUncovered(page);
	await sendComment(page);
	await expect(mark(page, 'your own phone')).toBeVisible();
	await expect(page.getByText('No longer waiting on you.')).toBeVisible();
});

test('beside its agent’s chat, answering with a comment half written says what was answered', async ({ page, request }) => {
	await start(page, request, { one: decision(ONE, 'one') });
	await sidebarThread(page, AGENT).click(); await waitForWsConnected(page);
	await page.locator('[data-decision-row], [data-decision-count]').first().click();
	await expect(body(page)).toBeVisible(); await page.waitForTimeout(600);
	await writeComment(page, 'takes a week to open', 'Can it be faster?');
	await body(page).locator('input').first().dispatchEvent('click');
	await page.getByRole('button', { name: 'Answer', exact: true }).dispatchEvent('click');
	await expectAnswered(page);
	await expect(commentEditor(page)).toHaveValue('Can it be faster?');
	await shot(page, 'answered-beside-chat');
	await sendComment(page);
	await expect(mark(page, 'takes a week to open')).toBeVisible();
	await expectAnswered(page);
});

test('threads that can’t be read say so with the server’s reference, and Retry brings them', async ({ page, request }) => {
	await start(page, request); await openActivity(page); await openItem(page, TASK);
	await comment(page, 'your own phone', 'When does it arrive?');
	await openItem(page, ONE);
	await page.route(THREADS, (route) => route.fulfill({ status: 500, json: { detail: 'Internal server error', reference: 'K7M2QX' } }));
	await openItem(page, TASK);
	await expect(page.getByText(UNREAD)).toBeVisible();
	await expect(page.getByText('Reference: K7M2QX')).toBeVisible();
	await page.unroute(THREADS);
	await page.getByRole('button', { name: 'Retry', exact: true }).click();
	await expect(mark(page, 'your own phone')).toBeVisible();
	await expect(page.getByText(UNREAD)).toHaveCount(0);
});

test('with room beside the text, threads and the box are cards there, and the text never moves', async ({ page, request }) => {
	await start(page, request); await wide(page); await openItem(page, ONE);
	const heading = body(page).getByRole('heading', { name: ONE }), before = await boxOf(heading);
	await comment(page, 'joint account', 'Whose names are on it?');
	await expect(card(page, 'Whose names')).toBeVisible();
	expect(await boxOf(heading)).toEqual(before);
	// Beside the text and level with its words, whole inside the pane.
	const at = await boxOf(card(page, 'Whose names')), text = await boxOf(body(page)), words = await boxOf(mark(page, 'joint account').first());
	expect(at.x).toBeGreaterThanOrEqual(text.x + text.width);
	expect(at.x - (text.x + text.width)).toBeLessThanOrEqual(24);
	expect(Math.abs(at.y - words.y)).toBeLessThanOrEqual(24);
	const around = await boxOf(pane(page));
	expect(at.x + at.width).toBeLessThanOrEqual(around.x + around.width);
	expect(await pane(page).evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
	// The next comment is written in the column, with nothing over the text.
	await drag(page, 'takes a week to open'); await commentButton(page).click();
	const editor = column(page).locator('[data-margin-card="composer"] textarea');
	await expect(editor).toBeFocused();
	await editor.fill('Can it be faster?\n\nWe leave on the 20th.\n\nIf not, say so.');
	await column(page).locator('[data-margin-card="composer"]').getByRole('button', { name: 'Comment', exact: true }).click();
	await expect(card(page, 'Can it be faster?')).toBeVisible();
	await expect(card(page, 'Can it be faster?').getByPlaceholder('Reply…')).toBeFocused();
	await expectClearOfBand(page, 'Can it be faster?');
	expect((await boxOf(heading)).x).toBe(before.x);
	// Escape lets the card go and nothing else closes; a press on the text does the same.
	const picked = column(page).locator('.chat-margin-card.selected');
	await expect(picked).toHaveCount(1);
	await page.keyboard.press('Escape');
	await expect(picked).toHaveCount(0);
	await expect(heading).toBeVisible();
	await mark(page, 'joint account').first().click();
	await expect(picked).toContainText('Whose names');
	await expect(page.getByRole('dialog')).toHaveCount(0);
	await heading.click();
	await expect(picked).toHaveCount(0);
	// Without the room it is a popover again.
	await page.getByRole('button', { name: 'Toggle sidebar', exact: true }).click(); await waitForPanelsToSettle(page);
	await page.setViewportSize({ width: 1440, height: 900 });
	await expect(column(page)).toHaveCount(0);
	await mark(page, 'joint account').first().click();
	await expect(page.getByRole('dialog')).toContainText('Whose names');
});

test('a card that makes the pane scroll leaves the text where it was', async ({ page, request }) => {
	await start(page, request); await wide(page); await page.setViewportSize({ width: 1920, height: 700 });
	await openItem(page, ONE);
	const scrolls = () => pane(page).evaluate((el) => el.scrollHeight > el.clientHeight);
	const heading = body(page).getByRole('heading', { name: ONE }), before = await boxOf(heading);
	expect(await scrolls()).toBe(false);
	await comment(page, 'Pays more, and takes a week', Array.from({ length: 12 }, (_, i) => `Line ${i + 1} of what I want to know.`).join('\n\n'));
	await expect(card(page, 'Line 1 of')).toBeVisible();
	await expect.poll(scrolls).toBe(true);
	expect((await boxOf(heading)).x).toBe(before.x);
});

test('on a short screen a picked card is brought above the docked control', async ({ page, request }) => {
	await start(page, request); await wide(page); await page.setViewportSize({ width: 1920, height: 560 });
	await openItem(page, ONE);
	await comment(page, 'Pays more, and takes a week', 'Is there a faster one?');
	await pane(page).evaluate((el) => { el.scrollTop = 0; });
	await card(page, 'Is there a faster one?').locator('.chat-margin-card').evaluate((el: HTMLElement) => el.click());
	await expect(card(page, 'Is there a faster one?').getByPlaceholder('Reply…')).toBeVisible();
	await expectClearOfBand(page, 'Is there a faster one?');
});

test('a decision wide enough for its column beside its agent’s chat keeps its card and the chat’s comments apart', async ({ page, request }) => {
	const { thread } = await start(page, request, { one: decision(ONE, 'one') });
	await page.setViewportSize({ width: 3400, height: 1100 });
	await sidebarThread(page, AGENT).click(); await waitForWsConnected(page);
	await answerWith(request, thread, 'The bank answers within a working day.');
	await chatComposer(page).fill('How long does the bank take?'); await sendButton(page).click();
	const message = page.locator('.messages .message').filter({ hasText: 'The bank answers within a working day.' });
	await expect(message).toBeVisible({ timeout: 30_000 });
	await answerWith(request, thread, 'Any time you like.');
	await page.locator('[data-decision-row], [data-decision-count]').first().click();
	await expect(body(page)).toBeVisible(); await waitForPanelsToSettle(page); await page.waitForTimeout(600);
	await comment(page, 'joint account', 'Whose names are on it?');
	await expect(card(page, 'Whose names')).toBeVisible();
	const picked = column(page).locator('.chat-margin-card.selected');
	await mark(page, 'joint account').first().click();
	await expect(picked).toHaveCount(1);
	// A press in the chat is outside the item: it lets nothing here go, and the chat's own comment is the chat's.
	const text = message.getByText('The bank answers within a working day.'), box = await boxOf(text);
	await page.mouse.dblclick(box.x + 40, box.y + box.height / 2);
	await expect(commentButton(page)).toHaveCount(1);
	await commentButton(page).click(); await commentEditor(page).fill('Which bank?');
	await page.getByRole('dialog').getByRole('button', { name: 'Comment', exact: true }).click();
	await expect(message.locator('.cm-comment-anchor')).toHaveCount(1);
	await expect(column(page).locator('[data-margin-card]')).toHaveCount(1);
	await expect(column(page)).not.toContainText('Which bank?');
	await expect(page.locator('.messages > .chat-margin')).toHaveCount(0);
	// One Escape closes one thing: the chat's open thread first, the item's picked card after it.
	await mark(page, 'joint account').first().click(); await expect(picked).toHaveCount(1);
	await message.locator('.cm-comment-anchor').first().click();
	const opened = page.getByRole('dialog').filter({ hasText: 'Which bank?' });
	await expect(opened).toBeVisible();
	await page.keyboard.press('Escape'); await expect(opened).toHaveCount(0);
	await expect(picked).toHaveCount(1);
	await page.keyboard.press('Escape'); await expect(picked).toHaveCount(0);
	await expect(body(page)).toBeVisible();
	await shot(page, 'column-beside-chat');
});

test.describe('on a phone', () => {
	test.use({ viewport: { width: 393, height: 852 }, hasTouch: true, isMobile: true });
	test('a comment is written and answered in the sheet, and the row counts the answer', async ({ page, request }) => {
		const { thread } = await start(page, request);
		await answerWith(request, thread, '[c2.1] Yours and Sam’s: both names stay on it.');
		await openActivity(page); await openItem(page, ONE);
		const state = await chosen(page);
		await comment(page, 'joint account', 'Whose names are on it?');
		await expect(mark(page, 'joint account')).toHaveAttribute('data-unread', /.*/, { timeout: 30_000 });
		await page.getByRole('button', { name: 'Your tasks', exact: true }).click();
		await expect(row(page, ONE)).toContainText('1 unread reply');
		await openItem(page, ONE);
		const { mid } = await place(page, 'joint account'); await page.touchscreen.tap(mid.x, mid.y);
		await expect(page.getByRole('dialog')).toContainText('both names stay on it');
		expect(await chosen(page)).toEqual(state);
	});
	test('a tap on an option’s words chooses it', async ({ page, request }) => {
		await start(page, request); await openActivity(page); await openItem(page, ONE);
		const { mid } = await place(page, 'Nothing changes'); await page.touchscreen.tap(mid.x, mid.y);
		expect((await chosen(page))[0]).toBe(true);
	});
	test('a finger held on an option’s words never chooses it', async ({ page, request, browserName }) => {
		test.skip(browserName !== 'chromium', 'only Chromium takes a held finger from a test');
		await start(page, request); await openActivity(page); await openItem(page, ONE);
		const state = await chosen(page);
		await hold(page, 'joint account'); await page.waitForTimeout(400);
		test.skip(await selected(page) === '', 'this browser selects nothing under a held finger, so it can’t stand for a phone');
		expect(await chosen(page)).toEqual(state);
	});
});

test.describe('frames', () => {
	for (const scheme of ['light', 'dark'] as const) for (const [device, width, height] of [['desktop', 1440, 900], ['phone', 393, 852]] as const) {
		test(`${device} ${scheme}`, async ({ page, request }) => {
			test.skip(!OUT, 'writes frames only when asked');
			await page.setViewportSize({ width: 1440, height: 900 });
			await page.emulateMedia({ colorScheme: scheme, reducedMotion: 'reduce' });
			const { thread } = await start(page, request);
			await answerWith(request, thread, '[c2.1] Yours and Sam’s: both names stay on it.');
			await openActivity(page); await openItem(page, ONE);
			await page.setViewportSize({ width, height }); await page.waitForTimeout(700);
			if (!(await body(page).isVisible())) await openItem(page, ONE);
			const name = (step: string) => `${step}-${device}-${scheme}`;
			await drag(page, 'joint account'); await expect(commentButton(page)).toBeVisible();
			await shot(page, name('1-selected'));
			await commentButton(page).click(); await commentEditor(page).fill('Whose names are on it?');
			await shot(page, name('2-box'));
			await sendComment(page);
			await expect(mark(page, 'joint account')).toHaveAttribute('data-unread', /.*/, { timeout: 30_000 });
			if (device === 'phone') await page.getByRole('button', { name: 'Your tasks', exact: true }).click();
			await expect(row(page, ONE)).toContainText('1 unread reply');
			await shot(page, name('3-row'));
			if (device === 'phone') await openItem(page, ONE);
			await mark(page, 'joint account').click();
			await expect(page.getByRole('dialog')).toContainText('both names stay on it');
			await shot(page, name('4-thread'));
		});
	}
});

test.describe('frames of the review fixes', () => {
	for (const scheme of ['light', 'dark'] as const) {
		for (const [device, width, height] of [['desktop', 1440, 900], ['phone', 393, 852]] as const) test(`answered and unread, ${device} ${scheme}`, async ({ page, request }) => {
			test.skip(!OUT, 'writes frames only when asked');
			await page.setViewportSize({ width: 1440, height: 900 });
			await page.emulateMedia({ colorScheme: scheme, reducedMotion: 'reduce' });
			await start(page, request);
			// Activity opens its first row, the task, by itself.
			await page.route(THREADS, (route) => route.fulfill({ status: 500, json: { detail: 'Internal server error', reference: 'K7M2QX' } }));
			await openActivity(page);
			await openItem(page, TASK);
			await page.setViewportSize({ width, height }); await page.waitForTimeout(700);
			if (!(await body(page).isVisible())) await openItem(page, TASK);
			await expect(page.getByText(UNREAD)).toBeVisible();
			await shot(page, `unread-threads-${device}-${scheme}`);
			await page.unroute(THREADS);
			await page.getByRole('button', { name: 'Retry', exact: true }).click(); await expect(page.getByText(UNREAD)).toHaveCount(0);
			if (device === 'phone') await page.getByRole('button', { name: 'Your tasks', exact: true }).click();
			await openItem(page, ONE);
			await writeComment(page, 'joint account', 'Whose names are on it?');
			await body(page).locator('input').first().dispatchEvent('click');
			await page.getByRole('button', { name: 'Answer', exact: true }).dispatchEvent('click');
			await expect(commentEditor(page)).toHaveValue('Whose names are on it?');
			await shot(page, `answered-writing-${device}-${scheme}`);
			await sendComment(page); await expectAnswered(page);
			await shot(page, `answered-sent-${device}-${scheme}`);
		});
		test(`cards beside the text, ${scheme}`, async ({ page, request }) => {
			test.skip(!OUT, 'writes frames only when asked');
			await page.emulateMedia({ colorScheme: scheme, reducedMotion: 'reduce' });
			await start(page, request); await wide(page); await openItem(page, ONE);
			await comment(page, 'joint account', 'Whose names are on it?');
			await expect(card(page, 'Whose names')).toBeVisible();
			await shot(page, `column-${scheme}`);
			await drag(page, 'takes a week to open'); await commentButton(page).click();
			await column(page).locator('textarea').last().fill('Can it be faster?');
			await shot(page, `column-writing-${scheme}`);
			await column(page).locator('[data-margin-card="composer"]').getByRole('button', { name: 'Comment', exact: true }).click();
			await expect(card(page, 'Can it be faster?').getByPlaceholder('Reply…')).toBeVisible();
			await shot(page, `column-picked-${scheme}`);
		});
	}
});
