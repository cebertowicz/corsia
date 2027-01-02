import fs from 'node:fs';
import path from 'node:path';
import { expect, type Locator, type Page } from '@playwright/test';
import { TEST_TOKEN } from '../support/corsia';
import { test } from '../support/test';
import { syntheticPng } from '../support/syntheticImages';
import { inEditorView } from '../support/liveDocument';
import { cell, cellContent, LAYOUTS, onlyIn, openTableDocument, savedText, type Layout } from '../support/tableCells';

/**
 * Words typed right after a link or a picture go after it, and its hidden address is saved as it was: in a line, a list item
 * and a table cell, with a mouse and on a phone, typed by key or composed the way a phone keyboard writes a word.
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

const PICTURE = 'typing-after-picture.png', WEB_PICTURE = 'see ![web tree](https://images.example.invalid/tree.png)', DRAWN_PICTURE = `see ![tree](${PICTURE})`;

/** Puts the picture the document draws beside it, in the workspace's own folder. */
async function seedPicture(page: Page) {
	const roots: Array<{ kind: string; path: string }> = (await (await page.request.get('/api/files/tree', { params: { token: TEST_TOKEN } })).json()).roots;
	fs.writeFileSync(path.join(roots.find((root) => root.kind === 'workspace')!.path, PICTURE), syntheticPng(64, 40));
}

/** Presses in the empty room at the right end of a line's or a cell's first row of text. */
async function pressEnd(page: Page, target: Locator, layout: Layout) {
	await target.scrollIntoViewIfNeeded();
	const box = (await target.boundingBox())!, x = box.x + box.width - 5, y = box.y + Math.min(box.height / 2, 14);
	if (layout.project === 'chromium-mobile') await page.touchscreen.tap(x, y); else await page.mouse.click(x, y);
}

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

			test(`a link erased with Backspace in a ${place} leaves no address behind, and what is typed next is not linked`, async ({ page }) => {
				test.setTimeout(120_000);
				const seeded = await openTableDocument(page, layout, { text: DOC }), target = at(page, 2);
				await pressBeside(page, target, layout);
				if (place === 'table cell') await expect(target.locator(cellContent(page))).toBeFocused();
				else await expect.poll(() => caretLine(page), { message: 'the caret is on the pressed line' }).toContain('erased');
				for (const _letter of 'erased shop') await page.keyboard.press('Backspace', { delay: 30 });
				await expect(target.locator('a, .cm-md-link')).toHaveCount(0);
				await page.keyboard.type('new', { delay: 30 });
				const marker = { line: /^Line three/, 'list item': /^- Item three/, 'table cell': /^\| Three/ }[place]!;
				const want = DOC.split('\n').map((line) => (marker.test(line) ? line.replace(erased, 'new') : line)).join('\n');
				await expect.poll(() => savedText(page, seeded), { message: 'the saved file', timeout: 20_000 }).toBe(want);
			});

			test(`words typed beside a picture in a ${place} are on screen, and no key leaves part of its address`, async ({ page }) => {
				test.setTimeout(120_000);
				await seedPicture(page);
				const before = document(DRAWN_PICTURE, WEB_PICTURE, DRAWN_PICTURE), seeded = await openTableDocument(page, layout, { text: before });
				await expect(page.locator('.md-editor .cm-md-image img').first(), 'the picture is drawn').toBeVisible();
				for (const n of [0, 1, 2]) {
					// An open cell with a picture is taller than when it is closed, so it is closed before the next cell is pressed.
					await page.getByText('Last line.', { exact: true }).click();
					await pressEnd(page, at(page, n), layout);
					if (place === 'table cell') await expect(at(page, n).locator(cellContent(page))).toBeFocused();
					else await expect.poll(() => caretLine(page), { message: 'the caret is on the pressed line' }).toContain(['one', 'two', 'three'][n]);
					if (n === 1) await page.keyboard.press('End');
					if (n < 2) await page.keyboard.type(' kept on', { delay: 30 }); else await page.keyboard.press('Backspace');
				}
				await expect(at(page, 0)).toContainText('kept on');
				await expect(at(page, 1)).toContainText('web tree kept on');
				// A drawn picture sits under its line, so the words read the same on either side of its markdown.
				const marker = { line: /^Line (one|two|three) /, 'list item': /^- Item (one|two|three) /, 'table cell': /^\| (One|Two|Three) +\| / }[place]!;
				const tidy = (text: string) => text.replace(/ +/g, ' ').replace(/ $/gm, '');
				const rows = (text: string) => text.split('\n').filter((line) => marker.test(line)).map((line) => line.replace(marker, '').replace(/\|$/, '').trim());
				await expect.poll(async () => rows(tidy(await savedText(page, seeded))), { message: 'the saved rows', timeout: 20_000 }).toEqual([
					expect.stringMatching(/^see (!\[tree\]\(typing-after-picture\.png\) kept on|kept on ?!\[tree\]\(typing-after-picture\.png\))$/),
					`${WEB_PICTURE} kept on`,
					expect.stringMatching(/^see( ?!\[tree\]\(typing-after-picture\.png\))?$/),
				]);
				const others = (text: string) => tidy(text).split('\n').filter((line) => !marker.test(line));
				expect(others(await savedText(page, seeded)), 'every other line is saved as it was').toEqual(others(before));
			});
		}

		test('a link left holding only a drawn picture stays, and so does the picture', async ({ page }) => {
			test.setTimeout(120_000);
			await seedPicture(page);
			const pictured = `[![tree](${PICTURE})x](https://example.com/pictured.html)`;
			const before = document(typed, composed, pictured), seeded = await openTableDocument(page, layout, { text: before });
			const target = PLACES[0][1](page, 2), picture = page.locator('.md-editor .cm-md-image img').first();
			await expect(picture, 'the picture is drawn').toBeVisible();
			await pressEnd(page, target, layout);
			await expect.poll(() => caretLine(page), { message: 'the caret is on the pressed line' }).toContain('Line three');
			await page.keyboard.press('Backspace');
			const want = before.split('\n').map((line) => (line.startsWith('Line three') ? line.replace('x](', '](') : line)).join('\n');
			await expect.poll(() => savedText(page, seeded), { message: 'the saved file', timeout: 20_000 }).toBe(want);
			await expect(picture, 'the picture is still drawn').toBeVisible();
		});
	});
}
