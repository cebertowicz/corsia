import path from 'node:path';
import { expect, type Page, type TestInfo } from '@playwright/test';
import { test } from '../support/test';
import { openSuggestionDocument } from '../support/docSuggestions';
import { closeComments, inResolved, openComments, resolvedList, showAllThreads } from '../support/commentDrawer';
import { enterDocumentEdit } from '../support/documentReading';
import { inEditorView } from '../support/liveDocument';
import { widen } from '../support/marginCards';
import { layouts } from '../support/liveConcurrency';

/** A frame of the page at rest: a panel still fading in shows the page through it. */
async function settledFrame(page: Page, info: TestInfo, name: string) {
	await page.evaluate(() => Promise.all(document.getAnimations()
		.filter((animation) => animation.effect?.getComputedTiming().iterations !== Infinity)
		.map((animation) => animation.finished.catch(() => undefined))));
	await page.screenshot({ path: path.join(process.env.CORSIA_INSERT_FRAMES || info.outputPath(), `${name}.png`) });
}

const text = '# About you\n\n# Work\n\n# Preferences\n';
const facts = [
	{ quote: '# About you', replacement: '\nFirst fact', body: 'First fact', insert_after: true },
	{ quote: '# About you', replacement: '\nSecond fact', body: 'Second fact', insert_after: true },
	{ quote: '# Work', replacement: '\nThird fact', body: 'Third fact', insert_after: true },
	{ quote: '# Work', replacement: '\nFourth fact', body: 'Fourth fact', insert_after: true },
	{ quote: '# Preferences', replacement: '\nFifth fact', body: 'Fifth fact', insert_after: true },
];

for (const [width, height, project] of layouts) {
	test(`insert-after suggestions stay independent at ${width}`, async ({ page, request }, info) => {
		test.skip(info.project.name !== project);
		test.setTimeout(90_000);
		await page.setViewportSize({ width, height });
		await page.emulateMedia({ colorScheme: 'light' });
		const { drawer, ids, row, accept, reject, storedText } = await openSuggestionDocument(page, request, text, facts);
		for (const id of ids) {
			await expect(page.locator(`.cm-suggestion-insert[data-suggestion-id="${id}"]`)).toHaveCount(1);
			await expect(page.locator(`.cm-suggestion-del[data-suggestion-id="${id}"]`)).toHaveCount(0);
		}
		await openComments(page, /^\d+ comments?\b/);
		await showAllThreads(drawer);
		await settledFrame(page, info, `insert-open-${width}`);
		await accept(ids[0]).click();
		await accept(ids[1]).click();
		await reject(ids[2]).click();
		await inResolved(drawer, () => expect(resolvedList(page).locator(`[data-comment-id="${ids[2]}"]`).getByRole('region', { name: /^rejected suggestion by / })).toBeVisible());
		await expect.poll(storedText).toBe('# About you\nFirst fact\nSecond fact\n\n# Work\n\n# Preferences\n');
		await settledFrame(page, info, `insert-decided-${width}`);
	});
}

const table = '# Plan\n\nIntro line.\n\n| Item | Owner | Due |\n| --- | --- | --- |\n| Alpha | Ana | Mon |\n| Bravo | Ben | Tue |\n\nClosing line.\n';
const lastRow = '| Bravo | Ben | Tue |';
const rowFacts = [
	{ quote: lastRow, replacement: '\n| Charlie | Cam | Wed |', body: 'Add Charlie', insert_after: true },
	{ quote: lastRow, replacement: '\nA new line.', body: 'Add a line', insert_after: true },
	{ quote: '| Alpha | Ana | Mon |', replacement: '\n| Middle | Mia | Mon |', body: 'Add a row between', insert_after: true },
];

for (const [width, height, project] of layouts) {
	for (const colorScheme of ['light', 'dark'] as const) {
		test(`lines suggested after a table row are drawn in the table at ${width} ${colorScheme}`, async ({ page, request }, info) => {
			test.skip(info.project.name !== project);
			test.setTimeout(90_000);
			await page.setViewportSize({ width, height });
			await page.emulateMedia({ colorScheme });
			const frame = (name: string) => settledFrame(page, info, `table-row-${name}-${width}-${colorScheme}`);
			const { drawer, ids, row, accept, reject, storedText } = await openSuggestionDocument(page, request, table, rowFacts);
			const rows = page.locator('.cm-md-table tr');
			const drawn = (id: string) => rows.locator(`.cm-suggestion-insert[data-suggestion-id="${id}"]`);
			const shown = () => rows.evaluateAll((all) => all.map((tr) => [...tr.querySelectorAll('th, td')].map((cell) =>
				cell.textContent || [...cell.querySelectorAll<HTMLElement>('.cm-suggestion-insert')].map((el) => `+${el.dataset.insert}`).join('')).join(' ').trim()));
			await expect.poll(shown).toEqual(['Item Owner Due', 'Alpha Ana Mon', '+Middle +Mia +Mon', 'Bravo Ben Tue', '+Charlie +Cam +Wed', '+A new line.']);
			await expect(page.locator('.cm-suggestion-del')).toHaveCount(0);
			await frame('drawn');

			// Pressing the drawn row opens its card, marks the row and leaves it in view beside or above the card.
			await drawn(ids[0]).first().click();
			const card = page.getByRole('region', { name: 'Comment threads', exact: true }).getByRole('region', { name: /^Comment by / }).filter({ hasText: 'Add Charlie' });
			await expect(card).toBeVisible();
			await expect(rows.locator('.cm-suggestion-focus')).toHaveCount(3);
			await expect(drawn(ids[0]).first()).toBeInViewport({ ratio: 1 });
			// Measured against the card's own panel: on a phone the sheet's scrim lies over the whole page, the row included.
			const uncovered = async () => {
				const panel = await page.locator('[data-popover], .drawer-panel').filter({ has: card }).boundingBox(), box = await rows.filter({ has: page.locator('.cm-suggestion-focus') }).boundingBox();
				if (!panel || !box) return false;
				return box.y + box.height <= panel.y || box.y >= panel.y + panel.height || box.x + box.width <= panel.x || box.x >= panel.x + panel.width;
			};
			await expect.poll(uncovered, 'the row is not under its card').toBe(true);
			await frame('focused');
			await page.keyboard.press('Escape');
			await expect(card).toHaveCount(0);
			// The row's padding opens it too, with no words under the pointer.
			await drawn(ids[0]).first().locator('xpath=ancestor::td').click({ position: { x: 2, y: 2 } });
			await expect(card).toBeVisible();
			await expect.poll(uncovered, 'the row pressed at its edge is not under its card').toBe(true);
			await page.keyboard.press('Escape');
			await expect(card).toHaveCount(0);

			await openComments(page);
			await showAllThreads(drawer);
			await expect(row(ids[0])).toContainText('After the last row');
			await expect(row(ids[2])).toContainText('After “Alpha”');
			await frame('listed');
			await accept(ids[0]).click();
			await expect.poll(storedText).toBe(table.replace(lastRow, `${lastRow}\n| Charlie | Cam | Wed |`));
			await reject(ids[1]).click();
			await expect.poll(shown).toEqual(['Item Owner Due', 'Alpha Ana Mon', '+Middle +Mia +Mon', 'Bravo Ben Tue', 'Charlie Cam Wed']);
			await frame('decided');
		});

		test(`a suggestion that splits the table and words added in a cell are drawn at ${width} ${colorScheme}`, async ({ page, request }, info) => {
			test.skip(info.project.name !== project);
			test.setTimeout(90_000);
			await page.setViewportSize({ width, height });
			await page.emulateMedia({ colorScheme });
			const frame = (name: string) => settledFrame(page, info, `table-split-${name}-${width}-${colorScheme}`);
			const alpha = '| Alpha | Ana | Mon |';
			const { drawer, ids, row, accept, storedText } = await openSuggestionDocument(page, request, table, [
				{ quote: alpha, replacement: '\n\nA new paragraph.', body: 'Add a paragraph', insert_after: true },
				{ quote: 'Ben', replacement: ' Smith', body: 'Add a surname', insert_after: true },
			]);
			const gap = page.locator('.cm-md-table tr.cm-suggestion-split'), added = (id: string) => page.locator(`.cm-md-table .cm-suggestion-insert[data-suggestion-id="${id}"]`);
			await expect(gap).toHaveCount(1);
			await expect(gap.locator('.cm-suggestion-insert')).toHaveAttribute('data-insert', 'A new paragraph.');
			await expect(added(ids[1])).toHaveAttribute('data-insert', ' Smith');
			await expect(page.locator('.cm-md-table td').filter({ hasText: 'Ben' }).locator('.cm-suggestion-insert')).toHaveCount(1);
			await expect(page.locator('.cm-suggestion-del')).toHaveCount(0);
			// The row below the break has left the table's grid; the row above has not.
			const border = (name: string) => page.locator('.cm-md-table td', { hasText: name }).evaluate((cell) => getComputedStyle(cell).borderLeftColor);
			expect(await border('Bravo')).toBe('rgba(0, 0, 0, 0)');
			expect(await border('Alpha')).not.toBe('rgba(0, 0, 0, 0)');
			await frame('drawn');
			await openComments(page);
			await showAllThreads(drawer);
			await expect(row(ids[0])).toContainText('Splits the table after “Alpha”');
			await frame('listed');
			// Accepting does what was drawn: the table ends after Alpha.
			await accept(ids[0]).click();
			await expect.poll(storedText).toBe(table.replace(alpha, `${alpha}\n\nA new paragraph.`));
			await expect(page.locator('.cm-md-table tr')).toHaveCount(2);
			await closeComments(page);
			await frame('accepted');
		});
	}
}

// A row far taller than the one suggested after it: a card, a sheet or a jump placed by the row above would lose the suggested one.
const tallRow = `| Northside | ${'Needs the lane kept clear on delivery day. '.repeat(9).trim()} |`;
const tallTable = `# Suppliers\n\nWho we buy from.\n\n| Name | Notes |\n| --- | --- |\n${tallRow}\n| Hale | Tuesdays |\n\n${'A closing line.\n\n'.repeat(30)}`;

for (const [width, height, project] of [...layouts, [1920, 1080, 'chromium-desktop']] as const) {
	test(`a row suggested after a tall one keeps its own place beside or above its card at ${width}`, async ({ page, request }, info) => {
		test.skip(info.project.name !== project);
		test.setTimeout(90_000);
		await page.setViewportSize({ width, height });
		const doc = await openSuggestionDocument(page, request, tallTable, [{ quote: tallRow, replacement: '\n| Riverbend | Mondays |', body: 'Add Riverbend', insert_after: true }], width === 1920 ? { splitWidth: 5000 } : {});
		if (width === 1920) await widen(page, doc);
		const row = page.locator('.cm-md-table tr.cm-suggestion-added'), card = page.getByRole('region', { name: /^Comment by / }).filter({ hasText: 'Add Riverbend' });
		await expect(row).toBeVisible();
		await row.scrollIntoViewIfNeeded();
		await row.locator('.cm-suggestion-insert').first().click();
		await expect(card).toBeVisible();
		const box = async () => (await row.boundingBox())!;
		if (width === 1920) {
			const margin = page.locator(`[data-margin-card="${doc.ids[0]}"]`);
			await expect(margin).toBeVisible();
			await expect.poll(async () => Math.abs((await margin.boundingBox())!.y - (await box()).y), 'the card starts level with the suggested row').toBeLessThanOrEqual(8);
		} else {
			const panel = page.locator('[data-popover], .drawer-panel').filter({ has: card });
			const clear = async () => { const at = await box(), over = (await panel.boundingBox())!; return at.y >= 0 && (at.y + at.height <= over.y || at.y >= over.y + over.height || at.x + at.width <= over.x || at.x >= over.x + over.width); };
			await expect.poll(clear, 'the suggested row is clear of its card').toBe(true);
			// Still so once the sheet has settled.
			await page.waitForTimeout(600);
			expect(await clear()).toBe(true);
		}
		await settledFrame(page, info, `table-tall-${width}`);
	});
}

const rowText = (n: number) => `| Row ${String(n).padStart(2, '0')} | Owner ${n} |`;
const longTable = `# Plan\n\nIntro line.\n\n| Item | Owner |\n| --- | --- |\n${Array.from({ length: 60 }, (_, i) => rowText(i + 1)).join('\n')}\n\nClosing line.\n`;

for (const [width, height, project] of layouts) {
	for (const place of ['read', 'edited in the middle', 'edited, cut by the top edge', 'edited, cut by the bottom edge']) {
		const editing = place !== 'read';
		test(`the row being ${place} stays put as rows are suggested and rejected around it at ${width}`, async ({ page, request }, info) => {
			test.skip(info.project.name !== project);
			test.setTimeout(120_000);
			await page.setViewportSize({ width, height });
			const { artifactId, params, reviewerId } = await openSuggestionDocument(page, request, longTable, []);
			if (editing) await enterDocumentEdit(page);
			await inEditorView(page, (view, pos) => {
				const line = view.lineBlockAt(pos);
				view.scrollDOM.scrollTop = line.top + line.height * 0.5 - view.scrollDOM.clientHeight / 2;
			}, longTable.indexOf('| Row 30'));
			await page.waitForTimeout(300);
			const box = (await page.locator('.cm-scroller').first().boundingBox())!;
			const tops = () => page.locator('.cm-md-table tr:not(.cm-suggestion-added)').evaluateAll((rows) => rows.map((row) => row.getBoundingClientRect().top));
			const inView = (await tops()).map((top, row) => ({ top, row })).filter(({ top }) => top >= box.y - 0.5 && top < box.y + box.height);
			// The row a reader's place is held on is the first whole one in view, to half a pixel; a cell is opened in the middle.
			const held = inView[editing ? Math.floor(inView.length / 2) : 0].row;
			const cell = page.locator('.cm-md-table tr:not(.cm-suggestion-added)').nth(held).locator('td').nth(1);
			if (editing) {
				if (project === 'chromium-mobile') await cell.tap(); else await cell.click();
				await expect(page.locator('.cm-md-cell-editor .cm-content')).toBeFocused();
				await page.keyboard.press('End');
				// End brings the caret into view a frame later: let that finish, so it doesn't add to the scroll below.
				await page.waitForTimeout(300);
				// Nothing is typed yet: for a while after a keystroke the server holds back agents' suggestions for that section.
				const top = (await tops())[held], cut = place.endsWith('top edge') ? box.y - 12 : place.endsWith('bottom edge') ? box.y + box.height - 12 : top;
				await inEditorView(page, (view, by) => { view.scrollDOM.scrollTop += by; }, top - cut);
				await expect.poll(async () => Math.abs((await tops())[held] - cut)).toBeLessThanOrEqual(1);
			}
			await page.waitForTimeout(300);
			// Every painted position from here on: a frame's message runs after that frame is painted.
			await page.evaluate((row) => {
				const seen: number[] = [], channel = new MessageChannel();
				const at = () => document.querySelectorAll('.cm-md-table tr:not(.cm-suggestion-added)')[row].getBoundingClientRect().top;
				channel.port1.onmessage = () => { seen.push(at()); requestAnimationFrame(() => channel.port2.postMessage(0)); };
				requestAnimationFrame(() => channel.port2.postMessage(0));
				Object.assign(window, { rowTops: seen });
			}, held);
			const moved = () => page.evaluate(() => {
				const seen = (window as unknown as { rowTops: number[] }).rowTops;
				return Math.max(...seen) - Math.min(...seen);
			});
			const places = { 'far above it': 2, 'just above it': held - 1, 'just below it': held, 'far below it': 58 };
			for (const [where, row] of Object.entries(places)) {
				const created = await request.post('/api/delegation/docs/comments', { params, data: {
					artifact_id: artifactId, quote: rowText(row), replacement: `\n| Added ${where} | Mia |`, body: `Add ${where}`, insert_after: true, as_session_id: reviewerId,
				} });
				expect(created.ok(), await created.text()).toBeTruthy();
				const { id } = (await created.json()).comment, drawn = page.locator(`.cm-md-table .cm-suggestion-insert[data-suggestion-id="${id}"]`);
				await expect(drawn).toHaveCount(2);
				await page.waitForTimeout(200);
				expect.soft(await moved(), `a row suggested ${where}`).toBeLessThanOrEqual(1);
				if (place === 'edited in the middle' && row === held - 1) await settledFrame(page, info, `table-editing-${width}`);
				const rejected = await request.post(`/api/comments/${id}/decision`, { params, data: { decision: 'reject' } });
				expect(rejected.ok(), await rejected.text()).toBeTruthy();
				await expect(drawn).toHaveCount(0);
				await page.waitForTimeout(200);
				expect.soft(await moved(), `that row rejected ${where}`).toBeLessThanOrEqual(1);
			}
			if (editing) {
				// The cell stayed open with its caret through every repaint.
				await page.keyboard.type('xy');
				await expect(cell).toContainText(/xy$/);
			}
		});
	}
}
