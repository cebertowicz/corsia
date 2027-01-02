import { createHash } from 'node:crypto';
import { readFileSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import type { Page } from '@playwright/test';
import { test, expect } from '../support/test';
import { createThread, loginByUrl, sidebarThread, TEST_TOKEN } from '../support/corsia';
import { openFilesButton } from '../support/documentBar';
import { createDocument } from '../support/documentOpen';
import { isolatedDb, setDeliveryPreference } from '../support/heldComments';
import { selectReadingPassage } from '../support/phoneReading';
import { raiseAsk } from '../support/reviewAsk';
import { settled } from '../support/reviewFixtures';
import { syntheticPng } from '../support/syntheticImages';

test.use({ seedPerTest: true, video: process.env.ACTIVITY_OUT ? 'on' : 'off' });

const PASSAGE = 'The first ring ships on Monday.';

/** Who a person's comments on a document were handed to, and whether each batch became a task for them. */
const handedTo = (artifactId: string): Array<{ recipient: string; state: string; task: boolean }> => JSON.parse(isolatedDb([
	'rows = connection.execute("SELECT recipient_id, state, delivered_node_id FROM doc_feedback_batches WHERE author_kind=\'user\' AND artifact_id=?", (sys.argv[2],)).fetchall()',
	'print(json.dumps([{"recipient": r[0], "state": r[1], "task": r[2] is not None} for r in rows]))',
], artifactId));

/** A document opened from Activity is a tab of the chat it came from, for as long as the person is on it there. */
test('a document opened from Activity uses its chat’s tabs', async ({ page, request }, info) => {
	test.setTimeout(180_000);
	page.setDefaultTimeout(15_000);
	const phone = info.project.name === 'chromium-mobile';
	await page.setViewportSize(phone ? { width: 393, height: 852 } : { width: 1440, height: 900 });
	const frame = async (name: string) => {
		await settled(page);
		await page.screenshot({ path: path.join(process.env.ACTIVITY_OUT ?? info.outputDir, `tabs-${phone ? 393 : 1440}-${name}.png`), animations: 'disabled' });
	};
	const openActivity = async (view: Page) => {
		if (phone) await view.getByRole('button', { name: 'Toggle sidebar' }).click();
		await view.getByRole('navigation', { name: 'Global' }).getByRole('button', { name: 'Activity' }).click();
	};

	const title = `activity-tabs-${Date.now()}`;
	const threadId = await createThread(request, title);
	const notes = await createDocument(request, threadId, `${title}-notes.md`);
	const planPath = path.join(path.dirname(notes.docPath), `${title}-plan.md`);
	const created = await request.put('/api/files/content', {
		params: { token: TEST_TOKEN },
		data: { path: planPath, text: `# Plan\n\n${PASSAGE}\n\nRead [the notes](./${notes.name}) first.\n`, thread_id: threadId, create: true },
	});
	expect(created.ok(), await created.text()).toBeTruthy();
	const planId = (await created.json()).artifact.id as string;
	await setDeliveryPreference(request, true);
	raiseAsk(threadId, planId, 'Review the plan');

	await loginByUrl(page);
	await openActivity(page);
	const row = page.locator('[data-activity-row]').filter({ hasText: 'Review the plan' });
	await expect(row).toBeVisible({ timeout: 20_000 });
	await row.click();
	const editor = page.locator('.pane-col .cm-content');
	await expect(editor).toContainText(PASSAGE);
	await frame('1-opened');

	await page.locator('.pane-col .cm-md-link-open', { hasText: 'the notes' }).click();
	await expect(editor, 'the link opens in the pane it was pressed in').toContainText(notes.body);
	if (phone) await expect(openFilesButton(page, 2)).toBeVisible();
	else {
		await expect(page.locator('.pane-col').getByRole('tab')).toHaveCount(2);
		await expect(page.locator('.pane-col').getByRole('tab', { selected: true }), 'the new tab is scrolled fully into the strip').toBeInViewport({ ratio: 0.99 });
		await expect(page.locator('.pane-col .tab-wrap.active .tab-close'), 'with its close').toBeInViewport({ ratio: 0.99 });
	}
	await frame('2-link-pressed');

	// Pressing the open row brings the item's own document back in front of the chat's other tabs.
	if (phone) {
		await openFilesButton(page, 2).click();
		await page.getByRole('dialog', { name: 'Open side panel items' }).getByRole('button', { name: /plan/i }).first().click();
	} else await row.click();
	await expect(editor).toContainText(PASSAGE);

	await selectReadingPassage(page, PASSAGE);
	await page.locator('.sel-comment').click();
	await page.getByPlaceholder('Comment, or @ to tag an agent').fill('Why Monday?');
	await page.locator('.composer').getByRole('button', { name: 'Comment', exact: true }).click();
	await expect.poll(() => handedTo(planId), { message: 'the comment reaches the chat’s agent', timeout: 20_000 })
		.toEqual([{ recipient: threadId, state: 'delivered', task: true }]);
	await frame('3-commented');

	if (phone) {
		const sheet = page.getByRole('dialog', { name: 'Document comments' });
		await sheet.getByRole('button', { name: 'Close', exact: true }).click();
		await expect(sheet).toBeHidden();
		await page.locator('main').getByRole('button', { name: /^Your tasks|^Notifications/ }).click();
		await page.getByRole('button', { name: 'Toggle sidebar' }).click();
	}
	await sidebarThread(page, title).click();
	await expect(page.getByRole('textbox', { name: /^Message/ })).toBeVisible();
	await expect(page.locator('.cm-content'), 'what was opened in Activity closed with it').toHaveCount(0);
	await expect(page.getByRole('tablist', { name: 'Open side panel items' })).toHaveCount(0);
	await frame('4-in-the-chat');
});

/** The strip lays its names out again as the pane opens, after its first scroll was already aimed. */
test('coming back to an item in Activity shows its tab among many', async ({ page, request }, info) => {
	test.skip(info.project.name === 'chromium-mobile', 'a phone names the open document instead of showing a strip');
	page.setDefaultTimeout(15_000);
	await page.setViewportSize({ width: 1440, height: 900 });
	const title = `activity-return-${Date.now()}`;
	const [many, one] = [await createThread(request, title), await createThread(request, `${title}-other`)];
	const tabs = [];
	for (const name of ['route-notes', 'permits-and-insurance', 'crew-leads', 'tool-list', 'budget', 'weather-plan']) {
		const doc = await createDocument(request, many, `${title}-${name}.md`);
		tabs.push({ kind: 'document', instanceId: `doc-${name}`, artifactId: doc.artifactId, path: doc.docPath, title: doc.name, threadId: null, loadedRevision: null, latestRevision: null, status: 'ready' });
	}
	const plan = await createDocument(request, many, `${title}-plan.md`);
	const signs = await createDocument(request, one, `${title}-signs.md`);
	raiseAsk(many, plan.artifactId, 'Review the plan');
	raiseAsk(one, signs.artifactId, 'Review the signs');
	await page.addInitScript(([id, open]) => {
		localStorage.setItem('corsia:artifactWorkspace:v1', JSON.stringify({
			threads: { [id as string]: { tabs: open, activeTabId: 'doc-route-notes', visible: true, activeSurface: 'artifact' } }, splitWidth: null,
		}));
	}, [many, tabs] as const);

	await loginByUrl(page);
	await page.getByRole('navigation', { name: 'Global' }).getByRole('button', { name: 'Activity' }).click();
	const row = (text: string) => page.locator('[data-activity-row]').filter({ hasText: text });
	const openTab = page.locator('.pane-col .tab-wrap.active');
	for (const [text, doc, count] of [['Review the plan', plan, 7], ['Review the signs', signs, 1], ['Review the plan', plan, 7]] as const) {
		await row(text).click();
		await expect(openTab).toContainText(doc.name);
		await expect(page.locator('.pane-col').getByRole('tab')).toHaveCount(count);
	}
	await expect(openTab, 'the open document’s tab is whole in the strip').toBeInViewport({ ratio: 0.99 });
});

/** The bar a closed document had is kept for its return, but only while the ask is still open. */
test('going back to a chat never moves the text, its ask still open or answered on another device meanwhile', async ({ page, request }, info) => {
	test.skip(info.project.name === 'chromium-mobile', 'on a phone the ask sits below the text');
	page.setDefaultTimeout(15_000);
	await page.setViewportSize({ width: 1440, height: 900 });
	const title = `ended-${Date.now()}`;
	const chats = [];
	for (const name of ['first', 'second']) {
		const id = await createThread(request, `${title}-${name}`);
		const doc = await createDocument(request, id, `${title}-${name}.md`);
		raiseAsk(id, doc.artifactId, `Review the ${name}`);
		chats.push({ id, name: `${title}-${name}`, doc });
	}
	await page.addInitScript((open) => {
		localStorage.setItem('corsia:artifactWorkspace:v1', JSON.stringify({ threads: Object.fromEntries(open.map(({ id, doc }) => [id, {
			tabs: [{ kind: 'document', instanceId: `doc-${id}`, artifactId: doc.artifactId, path: doc.docPath, title: doc.name, threadId: null, loadedRevision: null, latestRevision: null, status: 'ready' }],
			activeTabId: `doc-${id}`, visible: true, activeSurface: 'artifact',
		}])), splitWidth: null }));
	}, chats);
	await loginByUrl(page);
	const [first, second] = chats;
	const approve = page.getByRole('button', { name: /^Approve/ });
	const open = async (chat: typeof first) => {
		await sidebarThread(page, chat.name).click();
		await expect(page.locator('.cm-content')).toContainText(chat.doc.body);
	};
	/** Every place the chat's text is drawn at, frame by frame, from the press until its bar's own read has long answered. */
	const placesOnReturn = async (chat: typeof first) => {
		await page.evaluate((body) => {
			const tops: number[] = [];
			(window as unknown as { tops: number[] }).tops = tops;
			const read = () => {
				const text = [...document.querySelectorAll<HTMLElement>('.cm-content')].find((node) => node.offsetParent !== null && node.textContent?.includes(body));
				const top = text && Math.round(text.getBoundingClientRect().top);
				if (top !== undefined && top !== tops.at(-1)) tops.push(top);
				requestAnimationFrame(read);
			};
			requestAnimationFrame(read);
		}, chat.doc.body);
		const answered = page.waitForResponse((response) => response.url().includes(`/api/attention/${chat.doc.artifactId}/review`));
		await open(chat);
		await answered;
		await page.waitForTimeout(800);
		return page.evaluate(() => (window as unknown as { tops: number[] }).tops);
	};

	for (const chat of chats) { await open(chat); await expect(approve).toBeVisible(); }
	expect(await placesOnReturn(first), 'the ask is still open: the text is drawn under its bar from the first frame').toHaveLength(1);
	await expect(approve).toBeVisible();
	await open(second);

	const review = await (await request.get(`/api/attention/${first.doc.artifactId}/review`, { params: { token: TEST_TOKEN } })).json();
	const sent = await request.post(`/api/attention/${first.doc.artifactId}/clear`, {
		params: { token: TEST_TOKEN }, data: { token: TEST_TOKEN, outcome: 'answer', verdict: 'approved', note: null, hold_ids: review.hold_ids, doc_sha256: createHash('sha256').update(readFileSync(first.doc.docPath)).digest('hex') },
	});
	expect(sent.ok(), await sent.text()).toBeTruthy();
	// Long enough for the page to hear of it and read the closed document's ask again.
	await page.waitForTimeout(2_000);
	expect(await placesOnReturn(first), 'the ask ended: the text is drawn at its own place from the first frame').toHaveLength(1);
	await expect(approve).toBeHidden();
});

/** In a short row the other tabs give their room before the open one does, but never vanish while the row has room for both. */
test('the open file keeps its name among many tabs', async ({ page, request }, info) => {
	test.skip(info.project.name === 'chromium-mobile', 'a phone names the open document instead of showing a strip');
	test.setTimeout(120_000);
	page.setDefaultTimeout(15_000);
	await page.setViewportSize({ width: 1440, height: 900 });
	const title = `names-${Date.now()}`;
	const [many, one] = [await createThread(request, title), await createThread(request, `${title}-other`)];
	const tab = (artifactId: string, at: string, name: string) => ({ kind: 'document', instanceId: `doc-${name}`, artifactId, path: at, title: name, threadId: null, loadedRevision: null, latestRevision: null, status: 'ready' });
	const tabs = [];
	for (const name of ['permits-and-insurance', 'crew-leads', 'budget']) {
		const doc = await createDocument(request, many, `${title}-${name}.md`);
		tabs.push(tab(doc.artifactId, doc.docPath, doc.name));
	}
	const imageName = 'launch-screen.png';
	const imagePath = path.join(path.dirname(tabs[0].path), imageName);
	writeFileSync(imagePath, syntheticPng(900, 560));
	const registered = await request.post('/api/files/register', { params: { token: TEST_TOKEN }, data: { path: imagePath, thread_id: many } });
	expect(registered.ok(), await registered.text()).toBeTruthy();
	tabs.push(tab((await registered.json()).artifact.id, imagePath, imageName));
	// Names of one length, so the only difference between the two rows is how many tabs share them.
	const shared = await createDocument(request, many, `${title}-plan.md`);
	const alone = await createDocument(request, one, `${title}-sign.md`);
	raiseAsk(many, shared.artifactId, 'Review the plan');
	raiseAsk(one, alone.artifactId, 'Review the sign');
	await page.addInitScript(([id, open]) => {
		localStorage.setItem('corsia:artifactWorkspace:v1', JSON.stringify({
			threads: { [id as string]: { tabs: open, activeTabId: null, visible: true, activeSurface: 'artifact' } }, splitWidth: null,
		}));
	}, [many, tabs] as const);

	await loginByUrl(page);
	await page.getByRole('navigation', { name: 'Global' }).getByRole('button', { name: 'Activity' }).click();
	const openTab = page.locator('.pane-col .tab-wrap.active');
	const close = openTab.locator('.tab-close');
	const width = async (text: string, name: string) => {
		await page.locator('[data-activity-row]').filter({ hasText: text }).click();
		await expect(openTab).toContainText(name);
		await settled(page);
		await expect(openTab, `${name} is whole in the strip`).toBeInViewport({ ratio: 0.99 });
		await expect(close, 'with its close').toBeInViewport({ ratio: 0.99 });
		return (await openTab.boundingBox())!.width;
	};
	const row = () => openTab.evaluate((tab) => {
		const strip = tab.parentElement!.getBoundingClientRect();
		const others = [...tab.parentElement!.children].filter((other) => other !== tab);
		const shown = (parts: Element[]) => Math.max(0, ...parts.map((part) => {
			const box = part.getBoundingClientRect();
			return Math.min(box.right, strip.right) - Math.max(box.left, strip.left);
		}));
		const painted = (part: Element) => { const css = getComputedStyle(part); return css.backgroundColor !== 'rgba(0, 0, 0, 0)' || parseFloat(css.borderLeftWidth) + parseFloat(css.borderRightWidth) > 0; };
		const drawn = others.flatMap((other) => [...other.querySelectorAll('.tab > *, .tab-close'), ...[other, ...other.querySelectorAll('.tab')].filter(painted)]);
		const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
		return { width: strip.width, readable: 7.5 * rem, beside: shown(others), drawnBeside: shown(drawn), peek: 3 * rem };
	});
	for (const viewport of [1440, 1280, 1024, 900]) {
		await page.setViewportSize({ width: viewport, height: 900 });
		const byItself = await width('Review the sign', alone.name);
		const amongMany = await width('Review the plan', shared.name);
		await page.screenshot({ path: path.join(process.env.ACTIVITY_OUT ?? info.outputDir, `names-${viewport}.png`), animations: 'disabled' });
		const strip = await row();
		expect.soft(amongMany, `at ${viewport}, the open file's name is as readable as by itself, or readable enough`).toBeGreaterThanOrEqual(Math.min(byItself, strip.readable) - 4);
		if (strip.width >= strip.readable + strip.peek) {
			expect.soft(strip.beside, `at ${viewport}, part of the next tab shows beside it`).toBeGreaterThanOrEqual(strip.peek - 4);
		} else {
			// A resting tab's side padding is empty, so a sliver of it shows nothing. A pill that is painted counts whole.
			expect.soft(strip.drawnBeside, `at ${viewport}, no slice of the next tab too thin to show more than its close`).toBe(0);
		}
	}

	// Closing the side panel gives the row its room without resizing the window.
	await page.setViewportSize({ width: 1280, height: 900 });
	await width('Review the sign', alone.name);
	const drawn = openTab.getByTestId('middle-name-shown');
	await expect(drawn, 'beside the side panel the name is cut').toContainText('…');
	const panel = page.getByRole('button', { name: 'Toggle panel', exact: true });
	await panel.click();
	await expect(drawn, 'the name takes the room the side panel gave back').toHaveText(alone.name);
	await panel.click();
	await width('Review the plan', shared.name);

	// An image publishes no tools of its own, so its row is shorter than a document's in the same window.
	await page.setViewportSize({ width: 1440, height: 900 });
	await settled(page);
	await page.locator('.pane-col').getByRole('tab', { name: imageName }).click();
	await expect(openTab).toContainText(imageName);
	await settled(page);
	await page.screenshot({ path: path.join(process.env.ACTIVITY_OUT ?? info.outputDir, 'names-image.png'), animations: 'disabled' });
	await expect(drawn).toHaveText(imageName);
	await expect(close).toBeInViewport({ ratio: 0.99 });
});
