import { test } from '../support/test';
import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { expect, type Page, type APIRequestContext } from '@playwright/test';
import { openSuggestionDocument } from '../support/docSuggestions';
import { ITEMS, TEXT, FIRST, ALPHA, BRAVO, LAST, SUGGESTION, card, expectMarginColumnUp, geometry, open, pill, widen } from '../support/marginCards';
import { TEST_TOKEN } from '../support/corsia';
import { openResolved, resolvedList } from '../support/commentDrawer';
import { openDetails } from '../support/documentBar';
import { editorText } from '../support/liveDocument';

/**
 * Margin comments: open threads sit as cards beside their text, a cluster stacks, a picked card keeps its own line and pushes its
 * neighbours aside, a thread whose text is gone stays at its nearest line, each suggestion is its own card, the drawer lists only
 * resolved threads (newest first), and where the canvas is too narrow for the column the thread opens as a popover at the click
 * (on a phone, the sheet). Replaces the marker specs: there is no margin icon to press any more.
 */

// A skill file must load as a skill, so the history document opens with its front matter.
const SKILL_TEXT = `---\nname: demo\ndescription: A test skill.\n---\n\n${TEXT}`;

async function expectFirstCardAtColumnOrLine(page: Page, ids: string[]) {
	const [first] = await geometry(page, ids);
	expect(first.line, 'the first card has a line to measure').not.toBeNull();
	const { top, aboveBottom } = await page.locator('.drawer-comments.in-margin').evaluate((column) => ({
		top: column.getBoundingClientRect().top,
		aboveBottom: column.previousElementSibling!.getBoundingClientRect().bottom,
	}));
	expect(Math.abs(first.card!.top - Math.max(first.line!, top)), 'first card is at its line or column top').toBeLessThanOrEqual(1);
	expect(first.card!.top, 'first card does not overlap the preceding control').toBeGreaterThanOrEqual(aboveBottom);
	const conflicts = await page.locator('.canvas-comment-drawer.margin').evaluate((drawer) => {
		const column = drawer.querySelector('.drawer-comments.in-margin')!;
		const heads = [...drawer.children].filter((el) => el !== column).flatMap((el) => [el, ...el.querySelectorAll('*')]);
		const cards = [...column.querySelectorAll('[data-margin-card]')];
		const overlaps: string[] = [];
		for (const card of cards) {
			const c = card.getBoundingClientRect();
			for (const head of heads) {
				const h = head.getBoundingClientRect();
				if (h.width && h.height && c.left < h.right && c.right > h.left && c.top < h.bottom && c.bottom > h.top) overlaps.push(`${card.getAttribute('data-margin-card')} / ${head.tagName}.${head.className}`);
			}
			const walker = document.createTreeWalker(card, NodeFilter.SHOW_TEXT);
			while (walker.nextNode()) {
				const text = walker.currentNode;
				if (!text.textContent?.trim()) continue;
				const range = document.createRange(); range.selectNodeContents(text);
				for (const rect of range.getClientRects()) {
					const x = (rect.left + rect.right) / 2, y = (rect.top + rect.bottom) / 2;
					if (x < 0 || x >= innerWidth || y < 0 || y >= innerHeight) continue;
					const hit = document.elementFromPoint(x, y);
					if (hit && heads.some((head) => head === hit || head.contains(hit))) overlaps.push(`${card.getAttribute('data-margin-card')} text covered by ${hit.tagName}.${hit.className}`);
				}
			}
		}
		return overlaps;
	});
	expect(conflicts, 'column head does not cover any card or its visible text').toEqual([]);
}

test.beforeEach(async ({ page }, info) => {
	if (info.project.name === 'chromium-desktop') await page.setViewportSize({ width: 1440, height: 900 });
	await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'no-preference' });
});

test('@flow:doc-margin-cards every open thread is a card beside its text, a cluster stacks, and no icon stands in the left margin', async ({ page, request }, info) => {
	test.skip(info.project.name !== 'chromium-desktop', 'The column is a desktop layout; the phone keeps its sheet (below).');
	test.setTimeout(120_000);
	const doc = await open(page, request);
	for (let i = 0; i < doc.ids.length; i++) await expect(card(page, doc, i)).toHaveCount(1);
	// No margin marker and no pressable control in the rail the content padding reserves.
	expect(await page.locator('.cm-comment-marker, .cm-comment-rail button').count()).toBe(0);
	// Visible cards never overlap one another and keep document order.
	const rects = (await geometry(page, doc.ids)).filter((row) => row.card).map((row) => row.card!);
	const sorted = [...rects].sort((a, b) => a.top - b.top);
	for (let i = 1; i < sorted.length; i++) expect(sorted[i].top, 'cards do not overlap').toBeGreaterThanOrEqual(sorted[i - 1].bottom - 0.5);
	// The first card sits at its line unless the controls above the column block it.
	await expectFirstCardAtColumnOrLine(page, doc.ids);
	// Alpha and bravo share a line: bravo stacks below alpha instead of covering it.
	const [, alpha, bravo] = await geometry(page, doc.ids);
	expect(bravo.card!.top).toBeGreaterThanOrEqual(alpha.card!.bottom - 0.5);
	expect(alpha.card!.left).toBeCloseTo(bravo.card!.left, 0);
	// Each later card sits at its line or directly under the card above it with the 8 px gap (placeCards' GAP).
	// The column places cards as the text lays out, so the rule is read once they have settled.
	await expect.poll(async () => {
		const rows = (await geometry(page, doc.ids)).filter((row) => row.card && row.line != null).sort((a, b) => a.card!.top - b.card!.top);
		if (rows.length !== doc.ids.length) return Infinity;
		return Math.max(...rows.slice(1).map((row, i) => Math.abs(row.card!.top - Math.max(row.line!, rows[i].card!.bottom + 8))));
	}, { message: 'every card level with its line, or directly under the card above it' }).toBeLessThan(0.5);
	// At rest a card is the comment, its replies and a suggestion's diff and buttons: no reply field and no quote line until it is picked.
	for (const id of doc.ids) {
		await expect(page.locator(`[data-margin-card="${id}"] textarea`), 'no reply field on a card at rest').toHaveCount(0);
		await expect(page.locator(`[data-margin-card="${id}"] .quote`), 'no quote line on a card at rest').toHaveCount(0);
	}
});

test('@flow:doc-margin-cards a picked card keeps its own line, the cards around it step aside, and the text pick selects the card', async ({ page, request }, info) => {
	test.skip(info.project.name !== 'chromium-desktop', 'Desktop layout.');
	test.setTimeout(120_000);
	// Without the paragraph 3 suggestion, whose tall card sits above the cluster, the cards above bravo fit between the column's top and bravo's line.
	const doc = await open(page, request, { items: ITEMS.filter((_, i) => i !== SUGGESTION) });
	// Focusing a card adds its quote, replies and Reply field; the header (avatar, name, time) stays on its one row of the resting card.
	const headRow = () => card(page, doc, BRAVO).locator('.ct-head').evaluate((head) => {
		const top = (selector: string) => Math.round(head.querySelector(selector)!.getBoundingClientRect().top);
		return { height: Math.round(head.getBoundingClientRect().height), author: top('.ct-author'), time: top('.ct-at.full') };
	});
	const resting = await headRow();
	expect(Math.abs(resting.author - resting.time), 'name and time share a row at rest').toBeLessThanOrEqual(3);
	await card(page, doc, BRAVO).locator('.ct-head').click({ position: { x: 14, y: 10 } });
	await expect(card(page, doc, BRAVO).locator('.ct.focused')).toHaveCount(1);
	await expect.poll(async () => {
		const [, alpha, bravo] = await geometry(page, doc.ids);
		return Math.abs(bravo.card!.top - bravo.line!) <= 12 && alpha.card!.bottom <= bravo.card!.top + 0.5;
	}, { message: 'bravo level with its own line, alpha pushed above it' }).toBe(true);
	await expect.poll(headRow, { message: 'the focused header keeps its one row' }).toMatchObject({ height: resting.height });
	const focusedRow = await headRow();
	expect(Math.abs(focusedRow.author - focusedRow.time)).toBeLessThanOrEqual(3);
	// The highlight of the picked thread is deeper than the others.
	await expect(page.locator('.cm-comment-focused').first()).toBeVisible();
	// Picking highlighted text in the document picks its card, with no popover over the text.
	await page.locator('.cm-comment-anchor', { hasText: 'Paragraph 1 of the plan' }).first().click();
	await expect(card(page, doc, FIRST).locator('.ct.focused')).toHaveCount(1);
	await expect(page.locator('[data-popover]')).toHaveCount(0);
});

test('@flow:doc-margin-cards where the cards above a picked card do not fit, it follows them down, and no card goes above the column', async ({ page, request }, info) => {
	test.skip(info.project.name !== 'chromium-desktop', 'Desktop layout.');
	test.setTimeout(120_000);
	const doc = await open(page, request);
	// The cards from the column's top down to bravo; `flush` when each touches the one above it, with placeCards' GAP between.
	const stackToBravo = async () => {
		const top = await page.locator('.drawer-comments.in-margin').evaluate((column) => column.getBoundingClientRect().top);
		const rows = (await geometry(page, doc.ids)).sort((a, b) => a.card!.top - b.card!.top);
		const stack = rows.slice(0, rows.findIndex((row) => row.id === doc.ids[BRAVO]) + 1);
		const bravo = stack[stack.length - 1];
		return {
			cards: stack.length,
			flush: stack.every((row, i) => Math.abs(row.card!.top - (i ? stack[i - 1].card!.bottom + 8 : top)) <= 0.5),
			belowItsLine: bravo.line !== null && bravo.card!.top > bravo.line,
		};
	};
	// While the text is still laying out the cards can stand flush with nothing picked, so the slack at rest is seen before the pick: only the pick can close it.
	await expect.poll(stackToBravo, { message: 'at rest the cards above bravo stand at their lines, with room between them' }).toEqual({ cards: 4, flush: false, belowItsLine: true });
	await card(page, doc, BRAVO).locator('.ct-head').click({ position: { x: 14, y: 10 } });
	await expect(card(page, doc, BRAVO).locator('.ct.focused')).toHaveCount(1);
	await expect.poll(stackToBravo, { message: 'the cards above bravo stack from the column top, and bravo follows them, below its own line' }).toEqual({ cards: 4, flush: true, belowItsLine: true });
	// Whichever card is picked, none is lifted above the column's top, where nothing could scroll to it.
	for (let i = 0; i < doc.ids.length; i++) {
		await card(page, doc, i).locator('.ct-head').click({ position: { x: 14, y: 10 } });
		await expect(card(page, doc, i).locator('.ct.focused')).toHaveCount(1);
		await expect.poll(() => page.evaluate(() => Math.min(...[...document.querySelectorAll<HTMLElement>('[data-margin-card], [data-margin-head]')].map((el) => parseFloat(el.style.top)))),
			{ message: `card ${i} picked: no card above the column's top` }).toBeGreaterThanOrEqual(0);
	}
});

test('@flow:doc-margin-cards focusing a card below the visible column does not slide the cards off their lines', async ({ page, request }, info) => {
	test.skip(info.project.name !== 'chromium-desktop', 'Desktop layout.');
	test.setTimeout(120_000);
	const doc = await open(page, request);
	await expect(card(page, doc, FIRST)).toBeVisible();
	// The lowest card sits below the visible document; the cards scroll with it, so moving focus into one may scroll the document but never moves a card off its text.
	const columnScroll = await page.evaluate(() => {
		const column = document.querySelector<HTMLElement>('.drawer-comments.in-margin')!;
		const lowest = [...document.querySelectorAll<HTMLElement>('[data-margin-card]')].sort((a, b) => b.getBoundingClientRect().bottom - a.getBoundingClientRect().bottom)[0];
		lowest.querySelector<HTMLElement>('button, textarea, [contenteditable]')?.focus();
		return column.scrollTop;
	});
	expect(columnScroll, 'the column itself did not scroll').toBe(0);
	// The cards are placed a frame after the text moves a line, so the rule is read until it holds, within the test's own time.
	await expect(async () => {
		await expectFirstCardAtColumnOrLine(page, doc.ids);
		const rows = (await geometry(page, doc.ids)).sort((a, b) => a.card!.top - b.card!.top);
		expect(rows.map((row) => row.line), 'every card has a line to measure').not.toContain(null);
		for (let i = 1; i < rows.length; i++) {
			if (rows[i].line! >= rows[i - 1].card!.bottom + 8) {
				expect(Math.abs(rows[i].card!.top - rows[i].line!), 'unblocked card stays beside its line').toBeLessThanOrEqual(12);
			}
		}
	}).toPass();
});

test('@flow:doc-margin-cards from the text, Escape then Tab reaches the cards in document order with a focus ring, and Escape goes back', async ({ page, request }, info) => {
	test.skip(info.project.name !== 'chromium-desktop', 'Desktop layout.');
	test.setTimeout(120_000);
	const doc = await open(page, request);
	await expect(card(page, doc, FIRST)).toBeVisible();
	const text = page.locator('.cm-content');
	const before = await editorText(page);
	await page.locator('.cm-line', { hasText: 'Handoff plan' }).click();
	// Tab in the text indents, as in any editor; Escape first lets the next Tab leave it.
	await page.keyboard.press('Escape');
	const reached: string[] = [];
	for (let i = 0; i < 40 && reached.length < 2; i++) {
		await page.keyboard.press('Tab');
		const at = await page.evaluate(() => {
			const el = document.activeElement as HTMLElement;
			const style = getComputedStyle(el);
			return { card: el.closest<HTMLElement>('[data-margin-card]')?.dataset.marginCard ?? null, ring: `${style.outlineStyle} ${style.outlineWidth}` };
		});
		if (!at.card) continue;
		expect(at.ring, 'a focused card control shows the focus ring').toBe('solid 2px');
		if (reached.at(-1) !== at.card) reached.push(at.card);
	}
	expect(reached, 'the cards are reached in the order of their text').toEqual([doc.ids[FIRST], doc.ids[SUGGESTION]]);
	expect(await editorText(page), 'leaving the text typed nothing into it').toBe(before);
	await page.keyboard.press('Escape');
	await expect(text).toBeFocused();
	await expect(card(page, doc, FIRST), 'the column stays').toBeVisible();
});

/** Selects a stretch of a line no comment is on, starts a comment on it (the composer opens in the column beside it), and cancels it. */
async function cancelDraftOnLine(page: Page, doc: Awaited<ReturnType<typeof open>>) {
	const target = 'Paragraph 6 of the plan';
	const line = page.locator('.cm-line', { hasText: target }).first();
	// Widening the panes and raising the column both reflow the text; a click aimed while it still moves lands on another line.
	let last = Number.NaN;
	await expect.poll(async () => {
		const top = (await line.boundingBox())?.y ?? Number.NaN;
		const still = top === last;
		last = top;
		return still;
	}, { message: 'the line has stopped moving', intervals: [150] }).toBe(true);
	await line.click({ position: { x: 4, y: 4 } });
	await page.keyboard.press('Home');
	for (let i = 0; i < target.length; i++) await page.keyboard.press('Shift+ArrowRight');
	await expect.poll(() => page.evaluate(() => document.getSelection()?.toString() ?? '')).toBe(target);
	await page.locator('.sel-comment').click();
	const composer = page.locator('.canvas-comment-drawer.margin .margin-composer');
	await expect(composer.getByPlaceholder('Comment, or @ to tag an agent')).toBeFocused();
	await composer.getByRole('button', { name: 'Cancel', exact: true }).click();
	await expect(composer).toHaveCount(0);
	await expect(card(page, doc, FIRST), 'cancelling the draft keeps the column').toBeVisible();
	return target;
}

/** Types one character with focus in the text and checks it lands inside or at an end of the commented selection, not at the top. */
async function expectTypingAtSelection(page: Page, before: string, target: string) {
	expect(await editorText(page), 'reaching the text typed nothing into it').toBe(before);
	await page.keyboard.type('Z');
	const after = await editorText(page);
	let at = 0;
	while (at < before.length && before[at] === after[at]) at++;
	const from = before.indexOf(target), to = from + target.length;
	expect(after[at], 'the typed character is in the text').toBe('Z');
	expect(at, 'it lands inside or at an end of the commented selection, not above it').toBeGreaterThanOrEqual(from);
	expect(at, 'it lands inside or at an end of the commented selection, not below it').toBeLessThanOrEqual(to);
}

test('@flow:doc-margin-cards after a new comment is cancelled and the column closed, typing lands at the selection, never at the top', async ({ page, request }, info) => {
	test.skip(info.project.name !== 'chromium-desktop', 'The column beside the text is a desktop layout.');
	test.setTimeout(120_000);
	const doc = await open(page, request);
	const text = page.locator('.cm-content');
	const before = await editorText(page);
	const target = await cancelDraftOnLine(page, doc);
	// The comments control closes the column and, as a toggle, keeps focus; the keyboard goes back to the text from it.
	await pill(page).click();
	await expect(page.locator('[data-margin-card]')).toHaveCount(0);
	await expect(pill(page)).toBeFocused();
	for (let i = 0; i < 12 && !(await text.evaluate((el) => el === document.activeElement)); i++) await page.keyboard.press('Tab');
	await expect(text).toBeFocused();
	await expectTypingAtSelection(page, before, target);
});

test('@flow:doc-margin-cards after a new comment is cancelled, Escape in the column hands focus to the caret and typing lands at the selection', async ({ page, request }, info) => {
	test.skip(info.project.name !== 'chromium-desktop', 'The column beside the text is a desktop layout.');
	test.setTimeout(120_000);
	const doc = await open(page, request);
	const text = page.locator('.cm-content');
	const before = await editorText(page);
	const target = await cancelDraftOnLine(page, doc);
	// Focus in a card in the column, as Tab from the text reaches it; Escape there gives focus back to the caret, and the column stays.
	await card(page, doc, FIRST).getByRole('button').first().focus();
	await page.keyboard.press('Escape');
	await expect(text).toBeFocused();
	await expect(card(page, doc, FIRST), 'the column stays').toBeVisible();
	await expectTypingAtSelection(page, before, target);
});

test('@flow:doc-margin-cards each suggestion is its own card with Accept and Reject', async ({ page, request }, info) => {
	test.skip(info.project.name !== 'chromium-desktop', 'Desktop layout.');
	test.setTimeout(120_000);
	const doc = await open(page, request);
	for (const i of [SUGGESTION, SUGGESTION + 1]) {
		await expect(card(page, doc, i)).toHaveCount(1);
		await expect(card(page, doc, i).getByRole('button', { name: /^Accept(:|$)/ })).toBeVisible();
		await expect(card(page, doc, i).getByRole('button', { name: /^Reject(:|$)/ })).toBeVisible();
	}
	await card(page, doc, SUGGESTION).getByRole('button', { name: /^Reject(:|$)/ }).click();
	await expect(card(page, doc, SUGGESTION)).toHaveCount(0);
});

test('@flow:doc-margin-cards a thread whose text was deleted keeps its card at the nearest line, marked', async ({ page, request }, info) => {
	test.skip(info.project.name !== 'chromium-desktop', 'Desktop layout.');
	test.setTimeout(120_000);
	const doc = await open(page, request);
	await page.evaluate(() => {
		const content = document.querySelector<HTMLElement>('.cm-content')!;
		content.focus();
		const walker = document.createTreeWalker(content, NodeFilter.SHOW_TEXT);
		for (let node = walker.nextNode(); node; node = walker.nextNode()) {
			const at = node.textContent?.indexOf('Paragraph 1 of the plan') ?? -1;
			if (at < 0) continue;
			const range = document.createRange(); range.setStart(node, at); range.setEnd(node, at + 'Paragraph 1 of the plan'.length);
			const selection = getSelection()!; selection.removeAllRanges(); selection.addRange(range);
			return;
		}
	});
	await page.keyboard.press('Backspace');
	await expect(card(page, doc, FIRST)).toHaveCount(1);
	await expect(card(page, doc, FIRST).locator('.ct.orphaned')).toHaveCount(1);
	await expect(card(page, doc, FIRST).locator('.ct-orphan')).toHaveText('This text isn’t in the document');
	expect(await page.locator('.margin-aside-orphans, .orphans-button').count()).toBe(0);
});

test('@flow:doc-margin-cards the drawer lists only resolved threads, newest resolved first', async ({ page, request }, info) => {
	test.skip(info.project.name !== 'chromium-desktop', 'Desktop layout.');
	test.setTimeout(120_000);
	const doc = await open(page, request);
	for (const i of [ALPHA, FIRST, LAST]) {
		const resolved = await request.patch(`/api/comments/${doc.ids[i]}`, { params: doc.params, data: { resolved: true } });
		expect(resolved.ok(), await resolved.text()).toBeTruthy();
		// Resolution times are second-resolution: give each its own.
		await page.waitForTimeout(1100);
	}
	await page.reload();
	await page.locator('.thread-item').filter({ hasText: 'suggestions-owner-' }).first().click();
	await expect(page.locator('.cm-scroller')).toBeVisible();
	await widen(page, doc);
	// Resolved threads have left the column; the rest stay.
	await expect(card(page, doc, ALPHA)).toHaveCount(0);
	await expect(card(page, doc, BRAVO)).toHaveCount(1);
	await openResolved(page.getByRole('region', { name: 'Document comments', exact: true }));
	const order = () => resolvedList(page).locator('[data-comment-id]').evaluateAll((nodes) => nodes.map((node) => node.getAttribute('data-comment-id')));
	await expect.poll(order).toEqual([doc.ids[LAST], doc.ids[FIRST], doc.ids[ALPHA]]);
});

test('@flow:doc-margin-cards below the margin width a thread opens as a popover at the click, and on a phone as the sheet', async ({ page, request }, info) => {
	test.setTimeout(120_000);
	const mobile = info.project.name.includes('mobile');
	if (mobile) await page.setViewportSize({ width: 393, height: 852 });
	const doc = await open(page, request, { wide: false });
	await page.waitForTimeout(600);
	expect(await page.locator('[data-margin-card]').count()).toBe(0);
	const target = page.locator('.cm-comment-anchor', { hasText: 'Paragraph 1 of the plan' }).first();
	await target.click();
	if (mobile) {
		await expect(page.locator('[data-adaptive-drawer] .drawer-panel')).toBeVisible();
	} else {
		const popover = page.locator('[data-popover]');
		await expect(popover).toBeVisible();
		const [text, box] = [await target.boundingBox(), await popover.boundingBox()];
		// The popover is near the text that was pressed, not in a column.
		expect(Math.abs(box!.y - text!.y)).toBeLessThan(400);
		await expect(popover).toContainText(ITEMS[FIRST].body);
	}
	expect(doc.ids.length).toBe(ITEMS.length);
});

test('@flow:doc-margin-cards the column comes back when version history closes, however it is closed', async ({ page, request }, info) => {
	test.skip(info.project.name !== 'chromium-desktop', 'Desktop layout.');
	test.setTimeout(150_000);
	// Two saved versions give History something to list.
	const doc = await openSuggestionDocument(page, request, SKILL_TEXT, ITEMS, {
		splitWidth: 5000,
		// History is offered for guidance files only (a skill's SKILL.md), recorded in the workspace's Git: put the document where a skill lives.
		placeAt: (ownerId, workspace) => {
			execFileSync('git', ['init', '-q', workspace]);
			const folder = path.join(workspace, '.threads', ownerId, 'skills', 'demo');
			fs.mkdirSync(folder, { recursive: true });
			return path.join('.threads', ownerId, 'skills', 'demo', 'SKILL.md');
		},
		beforeOpen: async ({ docPath, ownerId }) => {
			for (const text of [`${SKILL_TEXT}\nA closing line.\n`, `${SKILL_TEXT}\nA closing line, kept.\n`]) {
				const saved = await request.put('/api/files/content', { params: { token: TEST_TOKEN }, data: { path: docPath, text, thread_id: ownerId } });
				expect(saved.ok(), await saved.text()).toBe(true);
			}
			expect(fs.existsSync(docPath)).toBe(true);
		},
	});
	await expect(page.locator('.cm-scroller')).toBeVisible();
	await widen(page, doc);
	await expect(card(page, doc, FIRST)).toBeVisible();
	// History sits in the Details panel and toggles the history drawer: open Details, as a person does, then press it.
	const history = { click: async () => (await openDetails(page)).getByRole('button', { name: 'History', exact: true }).click() };
	for (const close of ['the History button', 'the history drawer Close button'] as const) {
		await history.click();
		await expect(page.locator('[data-doc-history-drawer]')).toBeVisible();
		// While History is open the column is closed: that is unchanged.
		await expect(page.locator('[data-margin-card]')).toHaveCount(0);
		if (close === 'the History button') await history.click(); else await page.getByRole('button', { name: 'Close history', exact: true }).click();
		await expect(page.locator('[data-doc-history-drawer]'), close).toHaveCount(0);
		await expect(card(page, doc, FIRST), `cards are back after ${close}`).toBeVisible();
		await expectMarginColumnUp(page);
		expect(await page.locator('[data-margin-card]').count()).toBe(ITEMS.length);
	}
	// A reader who had the column closed before History opened does not get it opened after.
	await pill(page).click();
	await expect(page.locator('[data-margin-card]')).toHaveCount(0);
	await history.click();
	await expect(page.locator('[data-doc-history-drawer]')).toBeVisible();
	await history.click();
	await expect(page.locator('[data-doc-history-drawer]')).toHaveCount(0);
	await page.waitForTimeout(600);
	await expect(page.locator('[data-margin-card]')).toHaveCount(0);
});
