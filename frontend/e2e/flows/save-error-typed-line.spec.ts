import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { test } from '../support/test';
import { expect, type Page } from '@playwright/test';
import { raiseAsk } from '../support/reviewAsk';
import { inEditorView } from '../support/liveDocument';
import { seed, open, settled } from '../support/reviewFixtures';
import { enterDocumentEdit } from '../support/documentReading';

// The person types on the lowest line the editor allows, then the save fails.
// "keyboard" is a layout simulation: the page is cut to 456px with a 59px status bar; no real keyboard is involved.
test.use({ hasTouch: true, isMobile: true });

/** Where the typed line is, what lies on it, and how much of the page's height still shows document text. */
async function measure(page: Page) {
	const caret = await inEditorView(page, (view) => {
		const head = view.state.selection.main.head;
		const at = view.coordsAtPos(head);
		const start = view.domAtPos(view.state.doc.lineAt(head).from), end = view.domAtPos(head);
		const range = document.createRange();
		range.setStart(start.node, start.offset); range.setEnd(end.node, end.offset);
		const rectangles = [...range.getClientRects()].filter((r) => r.width && r.height);
		const last = rectangles.at(-1);
		const scroller = view.scrollDOM.getBoundingClientRect();
		return at && { left: at.left, top: at.top, bottom: at.bottom, scroller: { top: scroller.top, bottom: scroller.bottom, scrollTop: view.scrollDOM.scrollTop, padding: getComputedStyle(view.scrollDOM).scrollPaddingBottom }, text: last && { left: last.left, right: last.right, top: last.top, bottom: last.bottom } };
	}, null);
	return page.evaluate((caretAt) => {
		const box = (sel: string) => { const r = document.querySelector(sel)?.getBoundingClientRect(); return r && r.height ? [Math.round(r.top), Math.round(r.bottom)] : null; };
		const text = (x: number, y: number) => document.elementFromPoint(x, y)?.closest('.cm-scroller') != null;
		const over = !caretAt ? ['no caret'] : [caretAt.top + 2, (caretAt.top + caretAt.bottom) / 2, caretAt.bottom - 2]
			.map((y) => { const el = document.elementFromPoint(Math.max(30, caretAt.left - 6), y); return el?.closest('.cm-scroller') ? '' : `${Math.round(y)}: ${el ? (el.className || el.tagName) : 'off the page'}`; }).filter(Boolean);
		const messageTop = document.querySelector('.save-error')?.getBoundingClientRect().top ?? innerHeight;
		let rows = 0, first = -1, last = -1;
		for (let y = 0; y < messageTop; y++) if ([0.2, 0.5, 0.8].every((f) => text(innerWidth * f, y))) { rows++; if (first < 0) first = y; last = y; }
		const ink = caretAt?.text;
		const inkCovered = !ink ? ['no text'] : [ink.top + 1, (ink.top + ink.bottom) / 2, ink.bottom - 1].flatMap((y) => [ink.left + 1, (ink.left + ink.right) / 2, ink.right - 1].map((x) => text(x, y) ? '' : `${Math.round(x)},${Math.round(y)}`)).filter(Boolean);
		const line = document.querySelector('.cm-line'), lineHeight = line ? parseFloat(getComputedStyle(line).lineHeight) : 0;
		const buttons = [...document.querySelectorAll<HTMLElement>('[data-ask-card] button')].filter((b) => b.getBoundingClientRect().height > 0);
		const covered = buttons.filter((b) => { const r = b.getBoundingClientRect(); return !document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)?.closest('[data-ask-card]'); }).map((b) => (b.getAttribute('aria-label') || b.textContent || '').trim());
		return { innerHeight, caret: caretAt && [Math.round(caretAt.top), Math.round(caretAt.bottom)], scroller: caretAt?.scroller, text: caretAt?.text, typedLineCoveredBy: over, inkCovered, message: box('.save-error'), card: box('[data-ask-card]'),
			comment: box('.touch-comment-bar.offered .sel-comment'), readable: { px: rows, first, last, lineHeight, lines: lineHeight ? Math.round((rows / lineHeight) * 10) / 10 : null }, cardButtons: buttons.length, cardButtonsCovered: covered };
	}, caret);
}

for (const width of [393, 320]) for (const room of ['full', 'keyboard'] as const) for (const kind of ['live', 'ordinary', 'stale'] as const) {
	test(`typed line ${kind} ${room} ${width}`, async ({ page, request }) => {
		test.setTimeout(240_000);
		const OUT = process.env.UPLOAD_OUT ?? test.info().outputDir;
		let folder = '';
		const doc = await seed(request, 'Rollout plan', { folder: (threadId, workspace) => {
			if (kind === 'live') folder = path.join(workspace, `cannot-save-${threadId}`);
			else { execFileSync('git', ['init', '-q', workspace]); folder = path.join(workspace, '.threads', threadId, 'skills', 'rollout', 'evals'); }
			fs.mkdirSync(folder, { recursive: true });
			return folder;
		} });
		raiseAsk(doc.threadId, doc.artifactId, 'Check the rollout plan before the ring opens.');
		await open(page, doc, 'phone', 'light');
		if (room === 'keyboard') await page.addStyleTag({ content: ':root { --safe-top: 59px !important; }' });
		await page.setViewportSize({ width, height: room === 'keyboard' ? 456 : 851 }); await settled(page);
		await expect(page.locator('[data-ask-card]')).toHaveCount(1);
		const name = `${kind}-${room}-${width}`, found: Record<string, unknown> = {};
		try {
			await enterDocumentEdit(page);
			await page.locator('.cm-content').first().click();
			await inEditorView(page, (view) => { const at = view.state.doc.toString().indexOf('Step 3:'); view.dispatch({ selection: { anchor: view.state.doc.lineAt(at).to } }); view.focus(); }, null);
			// Enough new lines that the editor itself has scrolled the typed line to the lowest place it allows; the rest of the plan stays below.
			for (let n = 1; n <= 30; n++) { await page.keyboard.press('Enter'); await page.keyboard.type(`Typed ${n}`); }
			await expect.poll(() => fs.readFileSync(doc.docPath, 'utf8'), { timeout: 30_000 }).toContain('Typed 30');
			await settled(page);
			found.before = await measure(page);
			await page.screenshot({ path: path.join(OUT, `${name}-1-before.png`) });
			if (kind === 'stale') fs.writeFileSync(doc.docPath, fs.readFileSync(doc.docPath, 'utf8').replace('Step 1:', 'Step one:'));
			else { fs.chmodSync(doc.docPath, 0o444); fs.chmodSync(folder, 0o555); }
			await page.keyboard.type(' unsaved');
			await expect(page.locator('.save-error[role="alert"]')).toBeVisible({ timeout: 30_000 });
			await settled(page); await page.waitForTimeout(500);
			found.message = await page.locator('.save-error').innerText();
			found.after = await measure(page);
			await page.screenshot({ path: path.join(OUT, `${name}-2-message.png`) });
			const beforeKey = await inEditorView(page, (view) => ({ scroll: view.scrollDOM.scrollTop, left: view.coordsAtPos(view.state.selection.main.head)?.left ?? null }), null);
			await page.keyboard.type('x');
			await settled(page);
			const afterKey = await inEditorView(page, (view) => ({ scroll: view.scrollDOM.scrollTop, left: view.coordsAtPos(view.state.selection.main.head)?.left ?? null }), null);
			found.nextKey = { beforeKey, afterKey };
			await page.screenshot({ path: path.join(OUT, `${name}-next-key.png`) });
			if (beforeKey?.left != null && afterKey?.left != null && afterKey.left >= beforeKey.left) {
				expect.soft(Math.abs(afterKey.scroll - beforeKey.scroll), 'the next key does not scroll an unwrapped line').toBeLessThanOrEqual(1);
			}
			// Comment showing: the last typed word is selected where it is, with no scroll asked for.
			await inEditorView(page, (view) => { const head = view.state.selection.main.head; view.dispatch({ selection: { anchor: head - 7, head } }); }, null);
			await expect(page.locator('.touch-comment-bar.offered .sel-comment')).toBeVisible({ timeout: 10_000 });
			await settled(page);
			found.withComment = await measure(page);
			await page.screenshot({ path: path.join(OUT, `${name}-3-comment.png`) });
		} finally {
			fs.chmodSync(folder, 0o755); fs.chmodSync(doc.docPath, 0o644);
			fs.writeFileSync(path.join(OUT, `${name}.json`), JSON.stringify(found, null, 1));
		}
		const after = found.after as Awaited<ReturnType<typeof measure>>;
		expect.soft(after.typedLineCoveredBy, 'the caret is clear').toEqual([]);
		expect.soft(after.inkCovered, 'the typed letters are clear').toEqual([]);
		expect.soft(after.cardButtonsCovered, 'the card is clear').toEqual([]);
	});
}
