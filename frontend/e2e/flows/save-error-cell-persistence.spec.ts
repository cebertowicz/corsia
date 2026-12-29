import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { expect } from '@playwright/test';
import { test } from '../support/test';
import { inEditorView } from '../support/liveDocument';
import { raiseAsk } from '../support/reviewAsk';
import { seed, open, settled } from '../support/reviewFixtures';
import { enterDocumentEdit } from '../support/documentReading';

// Each insertion is checked before the next key can conceal a missing final character.
for (const surface of ['desktop', 'touch'] as const) for (const kind of ['plain', 'live'] as const) for (const place of ['cell', 'prose'] as const) {
	test.describe(`${surface} ${kind} ${place} persistence`, () => {
		test.use({ hasTouch: surface === 'touch', isMobile: surface === 'touch' });
		test('keeps every last keystroke in the document and file', async ({ page, request }) => {
			test.setTimeout(180_000);
			let folder = '';
			const doc = await seed(request, 'Persistence', { folder: (id, workspace) => {
				if (kind === 'plain') {
					execFileSync('git', ['init', '-q', workspace]);
					folder = path.join(workspace, '.threads', id, 'skills', 'persistence', 'evals');
				} else folder = path.join(workspace, `live-${id}`);
				fs.mkdirSync(folder, { recursive: true }); return folder;
			} });
			fs.appendFileSync(doc.docPath, '\n| Item | Owner |\n| --- | --- |\n| Alpha | Dana |\n');
			raiseAsk(doc.threadId, doc.artifactId, 'Check the rollout plan before the ring opens.');
			await page.setViewportSize(surface === 'touch' ? { width: 393, height: 700 } : { width: 1440, height: 900 });
			await open(page, doc, surface === 'touch' ? 'phone' : 'closed', 'light');
			await settled(page); await enterDocumentEdit(page);
			if (place === 'cell') {
				const cell = page.locator('.cm-md-table td').first();
				await cell.scrollIntoViewIfNeeded(); await cell.click();
				await expect(page.locator('.cm-md-cell-editor .cm-content')).toBeFocused();
				await page.keyboard.press('End');
			} else {
				await page.locator('.cm-content').first().click();
				await inEditorView(page, (view) => { const at = view.state.doc.lineAt(view.state.doc.toString().indexOf('Step 3:')).to; view.dispatch({ selection: { anchor: at } }); view.focus(); }, null);
			}
			for (let i = 0; i < 10; i++) {
				const token = ` item${i}last`;
				await page.keyboard.type(token + (i === 9 ? 'x' : ''));
				if (i === 9) await page.keyboard.press('Backspace');
				const expected = place === 'cell' ? `Alpha${Array.from({ length: i + 1 }, (_, j) => ` item${j}last`).join('')}` : `Step 3: the rollout proceeds to the next ring.${Array.from({ length: i + 1 }, (_, j) => ` item${j}last`).join('')}`;
				await expect.poll(() => inEditorView(page, (view) => view.state.doc.toString() as string, null), { message: `document after edit ${i + 1}`, timeout: 4000 }).toContain(expected);
				await expect.poll(() => fs.readFileSync(doc.docPath, 'utf8'), { message: `file after edit ${i + 1}`, timeout: 8000 }).toContain(expected);
			}
			if (kind === 'plain' && place === 'cell') {
				try {
					fs.chmodSync(doc.docPath, 0o444); fs.chmodSync(folder, 0o555);
					await page.keyboard.type(' pending');
					await expect(page.locator('.save-error')).toBeVisible({ timeout: 30_000 });
					await page.keyboard.type(' visiblelast');
					await expect.poll(() => inEditorView(page, (view) => view.state.doc.toString().includes(' pending visiblelast'), null), { timeout: 4000 }).toBe(true);
					fs.chmodSync(folder, 0o755); fs.chmodSync(doc.docPath, 0o644);
					await page.keyboard.type(' retry');
					await expect.poll(() => fs.readFileSync(doc.docPath, 'utf8').includes(' pending visiblelast'), { timeout: 30_000 }).toBe(true);
				} finally { fs.chmodSync(folder, 0o755); fs.chmodSync(doc.docPath, 0o644); }
			}
		});
	});
}
