import path from 'node:path';
import { expect } from '@playwright/test';
import { test } from '../support/test';
import { openSuggestionDocument } from '../support/docSuggestions';
import { inResolved, openComments, resolvedList, showAllThreads } from '../support/commentDrawer';
import { layouts } from '../support/liveConcurrency';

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
		await page.screenshot({ path: process.env.CORSIA_INSERT_FRAMES ? path.join(process.env.CORSIA_INSERT_FRAMES, `insert-open-${width}.png`) : info.outputPath(`insert-open-${width}.png`) });
		await accept(ids[0]).click();
		await accept(ids[1]).click();
		await reject(ids[2]).click();
		await inResolved(drawer, () => expect(resolvedList(page).locator(`[data-comment-id="${ids[2]}"]`).getByRole('region', { name: /^rejected suggestion by / })).toBeVisible());
		await expect.poll(storedText).toBe('# About you\nFirst fact\nSecond fact\n\n# Work\n\n# Preferences\n');
		await page.screenshot({ path: process.env.CORSIA_INSERT_FRAMES ? path.join(process.env.CORSIA_INSERT_FRAMES, `insert-decided-${width}.png`) : info.outputPath(`insert-decided-${width}.png`) });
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
			const frame = (name: string) => page.screenshot({ path: path.join(process.env.CORSIA_INSERT_FRAMES || info.outputPath(), `table-row-${name}-${width}-${colorScheme}.png`) });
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
				const panel = await page.locator('[data-popover], .drawer-panel').filter({ has: card }).boundingBox(), box = await drawn(ids[0]).first().boundingBox();
				if (!panel || !box) return false;
				const x = box.x + box.width / 2, y = box.y + box.height / 2;
				return x < panel.x || x > panel.x + panel.width || y < panel.y || y > panel.y + panel.height;
			};
			await expect.poll(uncovered, 'the row is not under its card').toBe(true);
			await frame('focused');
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
	}
}
