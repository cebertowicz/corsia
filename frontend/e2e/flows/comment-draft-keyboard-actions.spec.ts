import { expect, test } from '../support/test';
import { TEST_TOKEN } from '../support/corsia';
import type { APIRequestContext, Locator } from '@playwright/test';
import { seedLiveDocument, openLiveDocument } from '../support/liveDocument';
import { beginComment } from '../support/liveCommentProof';
import { settleMotion, settleRect } from '../support/sheetSettle';

const SHEET = '[data-adaptive-drawer] .drawer-panel';
const KEYBOARD = 336;

async function renameOwner(request: APIRequestContext, doc: { threadId: string; title: string }, title: string) {
	const response = await request.patch(`/api/threads/${doc.threadId}`, { params: { token: TEST_TOKEN }, data: { title } });
	expect(response.ok()).toBeTruthy();
	doc.title = title;
}

async function contentVisible(field: Locator) {
	return field.evaluate((el) => {
		const input = el as HTMLTextAreaElement, style = getComputedStyle(input), box = input.getBoundingClientRect();
		const owner = input.closest<HTMLElement>('.drawer-body')!, sheet = owner.getBoundingClientRect();
		const viewport = window.visualViewport;
		const top = Math.max(sheet.top + owner.clientTop, viewport?.offsetTop ?? 0);
		const bottom = Math.min(sheet.top + owner.clientTop + owner.clientHeight, (viewport?.offsetTop ?? 0) + (viewport?.height ?? innerHeight));
		const contentTop = box.top + (parseFloat(style.borderTopWidth) || 0) + (parseFloat(style.paddingTop) || 0);
		const contentBottom = box.bottom - (parseFloat(style.borderBottomWidth) || 0) - (parseFloat(style.paddingBottom) || 0);
		return document.activeElement === input && contentTop >= top - 0.5 && contentBottom <= bottom + 0.5;
	});
}

test.use({ hasTouch: true, isMobile: true });
test.beforeEach(async ({}, info) => {
	test.skip(info.project.name !== 'chromium-mobile', 'The phone sheet requires touch');
	test.skip(process.env.CORSIA_E2E_MOCK !== '1', 'Requires isolated synthetic state');
	test.setTimeout(300_000);
});

for (const size of [{ width: 320, height: 568 }, { width: 393, height: 852 }]) {
	test(`@flow:comment-draft-keyboard-actions @surface:documents Comment stays visible while typing at ${size.width}`, async ({ page, request }) => {
		await page.setViewportSize(size);
		const doc = await seedLiveDocument(request, `draft-actions-${size.width}`, Array.from({ length: 40 }, (_, i) => i === 3 ? 'target line for the map comment' : `line ${i} with ordinary text for the map`).join('\n\n'));
		if (size.width === 320) await renameOwner(request, doc, 'Maya Chen');
		await openLiveDocument(page, doc, 'line 0 with ordinary text');
		await beginComment(page, 'target line for the map comment');
		await settleRect(page, SHEET);
		if (size.width === 320) await expect(page.locator(`${SHEET} .rl-who`)).toContainText('Maya Chen');
		const field = page.getByPlaceholder('Comment, or @ to tag an agent');
		await field.fill('Typed reply, line one of the answer.\nLine two of the answer goes here.\nLine three, still typing the answer.');
		await field.blur();
		await field.tap();
		await page.setViewportSize({ width: size.width, height: size.height - KEYBOARD });
		await settleRect(page, SHEET);
		await settleMotion(page);
		const button = page.locator(SHEET).getByRole('button', { name: 'Comment', exact: true });
		const scroller = page.locator(`${SHEET} .drawer-body`);
		const visible = async () => button.evaluate((el) => {
			const row = el.getBoundingClientRect();
			const owner = el.closest<HTMLElement>('.drawer-body')!;
			const box = owner.getBoundingClientRect();
			return row.top >= box.top + owner.clientTop - 0.5 && row.bottom <= Math.min(box.top + owner.clientTop + owner.clientHeight, window.innerHeight) + 0.5;
		});
		await expect.poll(visible, 'Comment is fully visible when the keyboard opens').toBe(true);
		if (size.width === 320) await expect.poll(() => contentVisible(field), 'the field content box is visible').toBe(true);
		const documentScroll = await page.locator('.cm-scroller').evaluate(el => el.scrollTop);
		const sheetScroll = await scroller.evaluate(el => el.scrollTop);
		await field.press('End');
		await field.pressSequentially(' More words while typing into the draft.');
		await expect.poll(visible, 'Comment remains fully visible as the draft grows').toBe(true);
		if (size.width === 320) await expect.poll(() => contentVisible(field), 'the field content box remains visible').toBe(true);
		expect(await page.locator('.cm-scroller').evaluate(el => el.scrollTop), 'typing never scrolls the document').toBe(documentScroll);
		if (size.width === 393) {
			expect(sheetScroll, 'the wider sheet needs no initial scroll').toBe(0);
			expect(await scroller.evaluate(el => el.scrollTop), 'the wider sheet remains in place').toBe(0);
		}
	});
}

test('@flow:comment-draft-keyboard-actions @surface:documents the field stays visible with a wrapped recipient while typing at 320', async ({ page, request }) => {
	const size = { width: 320, height: 568 };
	await page.setViewportSize(size);
	const doc = await seedLiveDocument(request, 'draft-actions-wrapped', Array.from({ length: 40 }, (_, i) => i === 3 ? 'target line for the map comment' : `line ${i} with ordinary text for the map`).join('\n\n'));
	const name = 'Alexandra Morgan from the Product Design team';
	await renameOwner(request, doc, name);
	await openLiveDocument(page, doc, 'line 0 with ordinary text');
	await beginComment(page, 'target line for the map comment');
	await settleRect(page, SHEET);
	const who = page.locator(`${SHEET} .rl-who`);
	await expect(who).toContainText(name);
	await expect.poll(() => who.locator('.rl-name').evaluate(el => el.getClientRects().length)).toBeGreaterThan(1);
	const field = page.getByPlaceholder('Comment, or @ to tag an agent');
	await field.fill('Typed reply, line one of the answer.\nLine two of the answer goes here.\nLine three, still typing the answer.');
	await field.blur();
	await field.tap();
	await page.setViewportSize({ width: 320, height: size.height - KEYBOARD });
	await settleRect(page, SHEET);
	await settleMotion(page);
	await expect.poll(() => contentVisible(field), 'the field content box is visible').toBe(true);
	const documentScroll = await page.locator('.cm-scroller').evaluate(el => el.scrollTop);
	await field.press('End');
	await field.pressSequentially(' More words while typing into the draft.');
	await expect.poll(() => contentVisible(field), 'the field content box remains visible').toBe(true);
	expect(await page.locator('.cm-scroller').evaluate(el => el.scrollTop), 'typing never scrolls the document').toBe(documentScroll);
});

for (const recipient of [{ label: 'short', name: 'Maya Chen' }, { label: 'wrapped', name: 'Alexandra Morgan from the Product Design team' }]) {
 test(`@flow:comment-draft-keyboard-actions @surface:documents mid-draft text stays visible with ${recipient.label} recipient at 320`, async ({ page, request }) => {
	const size = { width: 320, height: 568 };
	await page.setViewportSize(size);
	const doc = await seedLiveDocument(request, 'long-draft-caret', Array.from({ length: 40 }, (_, i) => i === 3 ? 'target line for the map comment' : `line ${i} with ordinary text for the map`).join('\n\n'));
	await renameOwner(request, doc, recipient.name);
	await openLiveDocument(page, doc, 'line 0 with ordinary text');
	await beginComment(page, 'target line for the map comment');
	await settleRect(page, SHEET);
	const who = page.locator(`${SHEET} .rl-who`);
	await expect(who).toContainText(recipient.name);
	if (recipient.label === 'wrapped') {
		await expect.poll(() => who.locator('.rl-name').evaluate(el => el.getClientRects().length)).toBeGreaterThan(1);
	}
	const field = page.getByPlaceholder('Comment, or @ to tag an agent');
	const text = Array.from({ length: 30 }, (_, i) => `line ${i}`).join('\n');
	await field.fill(text);
	await field.blur();
	await field.tap();
	await page.setViewportSize({ width: 320, height: size.height - KEYBOARD });
	await settleRect(page, SHEET);
	await settleMotion(page);
	const offset = text.indexOf('line 15') + 4;
	await field.evaluate((el, position) => (el as HTMLTextAreaElement).setSelectionRange(position, position), offset);
	const documentScroll = await page.locator('.cm-scroller').evaluate(el => el.scrollTop);
	await field.pressSequentially('X');
	await expect.poll(() => contentVisible(field), 'the field content box is visible').toBe(true);
	if (recipient.label === 'short') {
		const button = page.locator(SHEET).getByRole('button', { name: 'Comment', exact: true });
		await expect.poll(() => button.evaluate(el => {
			const row = el.getBoundingClientRect(), owner = el.closest<HTMLElement>('.drawer-body')!, box = owner.getBoundingClientRect();
			return row.top >= box.top + owner.clientTop - 0.5 && row.bottom <= Math.min(box.top + owner.clientTop + owner.clientHeight, innerHeight) + 0.5;
		}), 'Comment is fully visible with a mid-draft caret').toBe(true);
	}
	expect(await page.locator('.cm-scroller').evaluate(el => el.scrollTop), 'typing does not move the document').toBe(documentScroll);
 });
}
