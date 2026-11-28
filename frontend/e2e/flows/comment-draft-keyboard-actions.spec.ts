import { expect, test } from '../support/test';
import { seedLiveDocument, openLiveDocument } from '../support/liveDocument';
import { beginComment } from '../support/liveCommentProof';
import { settleMotion, settleRect } from '../support/sheetSettle';

const SHEET = '[data-adaptive-drawer] .drawer-panel';
const KEYBOARD = 336;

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
		await openLiveDocument(page, doc, 'line 0 with ordinary text');
		await beginComment(page, 'target line for the map comment');
		await settleRect(page, SHEET);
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
		const documentScroll = await page.locator('.cm-scroller').evaluate(el => el.scrollTop);
		const sheetScroll = await scroller.evaluate(el => el.scrollTop);
		await field.press('End');
		await field.pressSequentially(' More words while typing into the draft.');
		await expect.poll(visible, 'Comment remains fully visible as the draft grows').toBe(true);
		expect(await page.locator('.cm-scroller').evaluate(el => el.scrollTop), 'typing never scrolls the document').toBe(documentScroll);
		if (size.width === 393) {
			expect(sheetScroll, 'the wider sheet needs no initial scroll').toBe(0);
			expect(await scroller.evaluate(el => el.scrollTop), 'the wider sheet remains in place').toBe(0);
		}
	});
}

test('@flow:comment-draft-keyboard-actions @surface:documents a mid-draft caret stays visible at 320', async ({ page, request }) => {
	const size = { width: 320, height: 568 };
	await page.setViewportSize(size);
	const doc = await seedLiveDocument(request, 'long-draft-caret', Array.from({ length: 40 }, (_, i) => i === 3 ? 'target line for the map comment' : `line ${i} with ordinary text for the map`).join('\n\n'));
	await openLiveDocument(page, doc, 'line 0 with ordinary text');
	await beginComment(page, 'target line for the map comment');
	await settleRect(page, SHEET);
	const field = page.getByPlaceholder('Comment, or @ to tag an agent');
	// Short lines do not wrap; this makes the caret line's position measurable from its line number.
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
	await expect.poll(() => field.evaluate((el) => {
		const input = el as HTMLTextAreaElement;
		const style = getComputedStyle(input), box = input.getBoundingClientRect();
		const owner = input.closest<HTMLElement>('.drawer-body')!;
		const sheet = owner.getBoundingClientRect();
		const line = input.value.slice(0, input.selectionEnd).split('\n').length - 1;
		const lineHeight = parseFloat(style.lineHeight);
		const top = box.top + input.clientTop + parseFloat(style.paddingTop) + line * lineHeight - input.scrollTop;
		const bottom = top + lineHeight;
		return document.activeElement === input && top >= Math.max(box.top + input.clientTop, sheet.top + owner.clientTop, 0) - 1 && bottom <= Math.min(box.top + input.clientTop + input.clientHeight, sheet.top + owner.clientTop + owner.clientHeight, innerHeight) + 1;
	}), 'the caret line is inside both the field and sheet').toBe(true);
	expect(await page.locator('.cm-scroller').evaluate(el => el.scrollTop), 'typing does not move the document').toBe(documentScroll);
});
