import { test } from '../support/test';
import { expect, type Page } from '@playwright/test';
import { selectLine } from '../support/liveCommentProof';
import { openLiveDocument, seedLiveDocument } from '../support/liveDocument';
import { reviewerSession } from '../support/liveConcurrency';
import { TEST_TOKEN } from '../support/corsia';
import { demoteAgent } from '../support/sharedLiveDocument';

// Findings run: the draft highlight at 393 when the selection comes from a real long-press (touch, held) and when the
// draft carries an @-tag. Asserts the mark is drawn; prints the page state either way.
const placeholder = 'Comment, or @ to tag an agent';
test.use({ viewport: { width: 393, height: 852 }, hasTouch: true, isMobile: true });
test.beforeEach(({}, info) => test.skip(info.project.name !== 'chromium-mobile', 'real touch gesture at 393'));

const marks = (page: Page) => page.evaluate(() => [...document.querySelectorAll('.cm-comment-pending')].map(m => ({ text: m.textContent, w: m.getBoundingClientRect().width })));

async function open(page: Page, request: Page['request'], stamp: string) {
	const word = `pomegranate${stamp.replace(/\D/g, '')}`;
	const document = await seedLiveDocument(request, `draft-lp-${stamp}`, `lead ${stamp}\nA line with the word ${word} in it.\ntail ${stamp}\n`);
	await openLiveDocument(page, document, `lead ${stamp}`);
	return { word };
}

test('@surface:live-document a long-press selection in Edit keeps the draft highlight while typing at 393', async ({ page, request }, testInfo) => {
	test.setTimeout(120_000);
	const stamp = `${Date.now()}`;
	const { word } = await open(page, request, stamp);
	const target = await page.locator('.cm-line').filter({ hasText: word }).evaluate((line, word) => {
		const walker = document.createTreeWalker(line, NodeFilter.SHOW_TEXT);
		for (let node = walker.nextNode() as Text | null; node; node = walker.nextNode() as Text | null) {
			const at = node.data.indexOf(word);
			if (at < 0) continue;
			const range = document.createRange();
			range.setStart(node, at + 2); range.setEnd(node, at + 5);
			const r = range.getBoundingClientRect();
			return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
		}
		return null;
	}, word);
	expect(target).not.toBeNull();
	const cdp = await page.context().newCDPSession(page);
	await cdp.send('Input.synthesizeTapGesture', { x: target!.x, y: target!.y, duration: 1200, tapCount: 1, gestureSourceType: 'touch' });
	await page.waitForTimeout(1200);
	const selected = await page.evaluate(() => document.getSelection()?.toString() ?? '');
	console.log('LP selected=' + JSON.stringify(selected));
	expect(selected).toContain(word.slice(2, 5));
	await expect(page.locator('.sel-comment')).toBeVisible();
	await page.locator('.sel-comment').click();
	const field = page.getByPlaceholder(placeholder);
	await expect(field).toBeVisible();
	await expect(page.locator('.cm-comment-pending')).not.toHaveCount(0);
	await field.pressSequentially('typing a comment', { delay: 20 });
	await expect(field).toHaveValue('typing a comment');
	const drawn = await marks(page);
	console.log('LP marks=' + JSON.stringify(drawn));
	await page.screenshot({ path: `${process.env.REPLAY_DIR ?? testInfo.outputDir}/item1-longpress-393.png`, animations: 'disabled' });
	expect(drawn.length, JSON.stringify(drawn)).toBeGreaterThan(0);
	expect(drawn.every(m => m.w > 0), JSON.stringify(drawn)).toBe(true);
	expect(drawn.map(m => m.text).join('')).toBe(selected);
});

test('@surface:live-document an @-tag typed into the draft keeps the highlight at 393', async ({ page, request }, testInfo) => {
	test.setTimeout(120_000);
	const stamp = `${Date.now()}`, quote = `tag draft ${stamp}`;
	const document = await seedLiveDocument(request, `draft-tag-${stamp}`, `lead ${stamp}\n${quote}\ntail ${stamp}\n`);
	const reviewer = await reviewerSession(request, stamp);
	// A person can tag only agents on the roster, so the reviewer is promoted the way a user would.
	const promoted = await request.patch(`/api/agents/${reviewer.id}?token=${TEST_TOKEN}`, { data: { responsibility: 'Reviews the draft.', active: true } });
	expect(promoted.ok(), await promoted.text()).toBeTruthy();
	try {
	await openLiveDocument(page, document, `lead ${stamp}`);
	await selectLine(page, quote);
	await page.locator('.sel-comment').click();
	const field = page.getByPlaceholder(placeholder);
	await expect(field).toBeVisible();
	await field.pressSequentially('hello @', { delay: 30 });
	await page.waitForTimeout(500);
	const options = page.getByRole('option');
	const optionCount = await options.count();
	console.log('TAG picker options=' + optionCount + ' marksWhilePickerOpen=' + JSON.stringify(await marks(page)));
	await page.screenshot({ path: `${process.env.REPLAY_DIR ?? testInfo.outputDir}/item1-tag-picker-393.png`, animations: 'disabled' });
	expect(optionCount, 'the picker offered no agent to tag').toBeGreaterThan(0);
	await page.keyboard.press('Enter');
	await field.pressSequentially(' please look', { delay: 20 });
	const drawn = await marks(page);
	console.log('TAG body=' + JSON.stringify(await field.inputValue()) + ' marks=' + JSON.stringify(drawn));
	await page.screenshot({ path: `${process.env.REPLAY_DIR ?? testInfo.outputDir}/item1-tag-after-393.png`, animations: 'disabled' });
	expect(drawn.map(m => m.text).join(''), JSON.stringify(drawn)).toBe(quote);
	expect(drawn.every(m => m.w > 0)).toBe(true);
	} finally { await demoteAgent(request, reviewer.id); }
});
