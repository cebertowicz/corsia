import { expect, type Locator, type Page } from '@playwright/test';
import { test } from '../support/test';
import { inEditorView } from '../support/liveDocument';
import { cell, cellContent, LAYOUTS, onlyIn, openTableDocument, savedText, type Layout } from '../support/tableCells';

/**
 * Words typed right after a link go after it, and the link's hidden address is saved as it was: in a line, a list item and a
 * table cell, with a mouse and on a phone, typed by key or composed the way a phone keyboard writes a word.
 */

const link = (name: string) => `[${name}](https://example.com/${name.replaceAll(' ', '-')}.html)`;
const typed = link('typed shop'), composed = link('composed shop'), erased = link('erased shop');
const erasedOnce = erased.replace('[erased shop]', '[erased sho]');

const document = (a: string, b: string, c: string) => [
	'# Typing after a link', '', 'Intro: the trailhead sign points the wrong way.', '',
	`Line one ${a}`, '', `Line two ${b}`, '', `Line three ${c}`, '',
	`- Item one ${a}`, `- Item two ${b}`, `- Item three ${c}`, '',
	'| Row | Notes about each of these rows, wide |', '| --- | --- |', `| One | ${a} |`, `| Two | ${b} |`, `| Three | ${c} |`, '',
	'Last line.', '',
].join('\n');
const DOC = document(typed, composed, erased);

const PLACES: Array<[string, (page: Page, n: number) => Locator]> = [
	['line', (page, n) => page.locator('.md-editor > .cm-editor > .cm-scroller > .cm-content > .cm-line', { hasText: ['Line one', 'Line two', 'Line three'][n] })],
	['list item', (page, n) => page.locator('.md-editor > .cm-editor > .cm-scroller > .cm-content > .cm-line', { hasText: ['Item one', 'Item two', 'Item three'][n] })],
	['table cell', (page, n) => cell(page, n + 1, 1)],
];

/** Presses in the empty room to the right of the link. A mouse moves a little between press and release, as a hand does. */
async function pressBeside(page: Page, target: Locator, layout: Layout) {
	await target.scrollIntoViewIfNeeded();
	const box = (await target.boundingBox())!, drawn = (await target.locator('a, .cm-md-link').first().boundingBox())!;
	const x = Math.min(box.x + box.width - 5, drawn.x + drawn.width + 40), y = drawn.y + drawn.height / 2;
	if (layout.project === 'chromium-mobile') { await page.touchscreen.tap(x, y); return; }
	await page.mouse.move(x, y);
	await page.mouse.down();
	await page.mouse.move(x - 1, y);
	await page.mouse.up();
}

/** The text of the line the document's caret is on. */
const caretLine = (page: Page) => inEditorView(page, (view) => view.state.doc.lineAt(view.state.selection.main.head).text as string, null);

/** Writes a word the way a phone keyboard does: the word so far is put in place again at each letter, then kept. */
async function compose(page: Page, word: string) {
	const session = await page.context().newCDPSession(page);
	for (let n = 1; n <= word.length; n++) {
		await session.send('Input.imeSetComposition', { text: word.slice(0, n), selectionStart: n, selectionEnd: n });
		await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
	}
	await session.send('Input.insertText', { text: word });
}

for (const layout of LAYOUTS.filter((l) => l.width !== 900)) {
	test.describe(`@flow:doc-typing-after-link @surface:documents at ${layout.width}`, () => {
		test.beforeEach(({}, testInfo) => onlyIn(layout, testInfo));
		for (const [place, at] of PLACES) {
			test(`words typed after a link in a ${place} follow it, and its address is saved unchanged`, async ({ page }) => {
				test.setTimeout(120_000);
				const seeded = await openTableDocument(page, layout, { text: DOC });
				const writes: Array<() => Promise<void>> = [
					() => page.keyboard.type(' kept on', { delay: 30 }),
					() => compose(page, 'kept'),
					() => page.keyboard.press('Backspace'),
				];
				for (const [n, write] of writes.entries()) {
					await pressBeside(page, at(page, n), layout);
					if (place === 'table cell') await expect(at(page, n).locator(cellContent(page))).toBeFocused();
					else await expect.poll(() => caretLine(page), { message: 'the caret is on the pressed line' }).toContain(['typed', 'composed', 'erased'][n]);
					await write();
				}
				await expect(at(page, 0)).toContainText('typed shop kept on');
				await expect(at(page, 1)).toContainText('composed shopkept');
				await expect(at(page, 2)).toContainText(/erased sho$/);
				const edited = document(`${typed} kept on`, `${composed}kept`, erasedOnce).split('\n'), marker = { line: /^Line/, 'list item': /^- Item/, 'table cell': /^\| (One|Two|Three)/ }[place]!;
				const want = DOC.split('\n').map((line, i) => (marker.test(line) ? edited[i] : line)).join('\n');
				await expect.poll(() => savedText(page, seeded), { message: 'the saved file', timeout: 20_000 }).toBe(want);
			});
		}
	});
}
