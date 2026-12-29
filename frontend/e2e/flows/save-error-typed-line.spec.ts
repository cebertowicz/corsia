import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { test } from '../support/test';
import { expect, type Page } from '@playwright/test';
import { raiseAsk } from '../support/reviewAsk';
import { inEditorView } from '../support/liveDocument';
import { seed, open, settled, comment } from '../support/reviewFixtures';
import { isolatedDb } from '../support/heldComments';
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
		// Other buttons the Comment button stands on: an answer the person needs must never be among them.
		const offer = document.querySelector('.touch-comment-bar.offered .sel-comment')?.getBoundingClientRect();
		const underComment = !offer ? [] : [...document.querySelectorAll<HTMLElement>('button')].filter((b) => { if (b.closest('.touch-comment-bar')) return false; const r = b.getBoundingClientRect(); return r.width > 0 && getComputedStyle(b).visibility !== 'hidden' && r.left < offer.right && offer.left < r.right && r.top < offer.bottom && offer.top < r.bottom; }).map((b) => { const r = b.getBoundingClientRect(); return { name: (b.getAttribute('aria-label') || b.textContent || '').trim(), box: [r.left, r.top, r.right, r.bottom].map(Math.round), button: [offer.left, offer.top, offer.right, offer.bottom].map(Math.round), centreTaken: !b.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)) }; });
		return { fontSize: getComputedStyle(document.querySelector('.cm-content')!).fontSize, underComment, innerHeight, caret: caretAt && [Math.round(caretAt.top), Math.round(caretAt.bottom)], scroller: caretAt?.scroller, text: caretAt?.text, typedLineCoveredBy: over, inkCovered, message: box('.save-error'), card: box('[data-ask-card]'),
			comment: box('.touch-comment-bar.offered .sel-comment'), readable: { px: rows, first, last, lineHeight, lines: lineHeight ? Math.round((rows / lineHeight) * 10) / 10 : null }, cardButtons: buttons.length, cardButtonsCovered: covered };
	}, caret);
}

/** The message goes while a save is tried again and returns when it fails: wait until it has stood for a second, so a picture and its figures show one state. */
async function messageStands(page: Page) {
	let since = 0;
	await expect.poll(async () => {
		if (!await page.locator('.save-error[role="alert"]').isVisible()) since = 0; else since ||= Date.now();
		return since > 0 && Date.now() - since > 1000;
	}, { timeout: 30_000, intervals: [100] }).toBe(true);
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
			await settled(page); await messageStands(page);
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
			await settled(page); await messageStands(page);
			found.withComment = await measure(page);
			await page.screenshot({ path: path.join(OUT, `${name}-3-comment.png`) });
			// The keyboard's owner gone, as when the person reaches for an answer on the card.
			await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
			await settled(page); await messageStands(page);
			found.unfocused = await measure(page);
			await page.screenshot({ path: path.join(OUT, `${name}-4-unfocused.png`) });
		} finally {
			fs.chmodSync(folder, 0o755); fs.chmodSync(doc.docPath, 0o644);
			fs.writeFileSync(path.join(OUT, `${name}.json`), JSON.stringify(found, null, 1));
		}
		const after = found.after as Awaited<ReturnType<typeof measure>>;
		expect.soft(after.typedLineCoveredBy, 'the caret is clear').toEqual([]);
		expect.soft(after.inkCovered, 'the typed letters are clear').toEqual([]);
		expect.soft(after.cardButtonsCovered, 'the card is clear').toEqual([]);
		for (const state of ['after', 'withComment', 'unfocused']) {
			const at = found[state] as typeof after;
			expect.soft(at.message![1], `${state}: the message ends above the card`).toBeLessThanOrEqual(at.card![0]);
		}
	});
}

for (const surface of ['desktop', 'touch'] as const) {
	test.describe(`save room lifecycle ${surface}`, () => {
		test.use({ hasTouch: surface === 'touch', isMobile: surface === 'touch' });
		test(`preserves the original end room and restores notice room`, async ({ page, request }) => {
			test.setTimeout(120_000);
			const out = process.env.UPLOAD_OUT ?? test.info().outputDir;
			let folder = '';
			const doc = await seed(request, 'Room lifecycle', { folder: (id, workspace) => {
				folder = path.join(workspace, `room-${id}`); fs.mkdirSync(folder, { recursive: true }); return folder;
			} });
			const parent = await comment(request, doc, 'Please check the final step.', 12);
			await page.setViewportSize(surface === 'touch' ? { width: 393, height: 456 } : { width: 1440, height: 900 });
			await open(page, doc, surface === 'touch' ? 'phone' : 'closed', 'light');
			if (surface === 'touch') {
				await page.addStyleTag({ content: ':root { --safe-top: 59px !important; }' });
				await page.setViewportSize({ width: 393, height: 456 });
			} else {
				// Keep the final comment below the viewport so its unread reply offers a jump.
				await page.setViewportSize({ width: 1440, height: 456 });
			}
			await enterDocumentEdit(page);
			// The first line, so the commented last step stays below the screen: a click in the middle can land on the last line and bring it into view.
			await page.locator('.cm-line').first().click();
			await settled(page);
			const spacing = async () => page.evaluate(async () => {
				const root = document.querySelector<HTMLElement>('.doc-main')!;
				const canvas = root.closest<HTMLElement>('.doc')!;
				const content = root.querySelector<HTMLElement>('.cm-content')!;
				const scroller = root.querySelector<HTMLElement>('.cm-scroller')!;
				const room = parseFloat(getComputedStyle(root).getPropertyValue('--document-comment-room')) || 0;
				const baselineEnd = root.classList.contains('touch-reading') ? Math.max(innerHeight * 0.4, room + 16) : innerHeight * 0.4;
				const end = parseFloat(getComputedStyle(content).paddingBottom);
				const scroll: Record<string, string> = {};
				for (const [name, jump, pill] of [['neither', false, false], ['jump', true, false], ['pill', false, true], ['both', true, true]] as const) {
					canvas.toggleAttribute('data-notice-jump', jump); canvas.toggleAttribute('data-notice-below', pill);
					await new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));
					scroll[name] = getComputedStyle(scroller).scrollPaddingBottom;
				}
				canvas.removeAttribute('data-notice-jump'); canvas.removeAttribute('data-notice-below');
				return { end, baselineEnd, scroll };
			});
			try {
				const before = await spacing();
				fs.chmodSync(doc.docPath, 0o444); fs.chmodSync(folder, 0o555);
				await page.keyboard.type(' unsaved');
				await expect(page.locator('.save-error')).toBeVisible({ timeout: 30_000 });
				await settled(page);
				const during = await spacing();
				fs.chmodSync(folder, 0o755); fs.chmodSync(doc.docPath, 0o644);
				await page.keyboard.type(' saved');
				await expect(page.locator('.save-error')).toHaveCount(0, { timeout: 30_000 });
				await settled(page);
				const after = await spacing();
				fs.writeFileSync(path.join(out, `room-${surface}.json`), JSON.stringify({ before, during, after }, null, 2));
				expect.soft(before.end, 'original end padding').toBeCloseTo(before.baselineEnd, 0);
				expect.soft(during.end, 'end padding while the message is present').toBeGreaterThanOrEqual(before.baselineEnd - 1);
				expect.soft(after.end, 'end padding after the message').toBeGreaterThanOrEqual(before.baselineEnd - 1);
				expect.soft(after.scroll, 'notice clearance is restored').toEqual(before.scroll);

				// Exercise the actual jump control after the save recovers, not just its canvas attribute.
				const reply = randomUUID().replace(/-/g, '');
				isolatedDb(["connection.execute(\"INSERT INTO doc_comments (id, artifact_id, parent_id, author, author_kind, author_thread_id, body, created_at, updated_at) VALUES (?, ?, ?, 'Reviewer', 'agent', ?, 'Please review.', strftime('%Y-%m-%dT%H:%M:%f+00:00','now','+1 second'), strftime('%Y-%m-%dT%H:%M:%f+00:00','now','+1 second'))\", (sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5]))"], reply, doc.artifactId, parent, doc.threadId);
				await page.evaluate(async (id) => (await import('/src/lib/stores/docComments.ts')).loadComments(id), doc.artifactId);
				await expect(page.locator('[data-doc-jump] button')).toBeVisible();
				await expect(page.locator('.doc')).toHaveAttribute('data-notice-jump', '');
				const actualJumpRoom = await page.locator('.doc-main .cm-scroller').first().evaluate((node) => getComputedStyle(node).scrollPaddingBottom);
				expect(actualJumpRoom, 'the real jump control receives its original room after recovery').toBe(before.scroll.jump);
				await page.screenshot({ path: path.join(out, `room-${surface}-real-jump.png`) });
				const end = await inEditorView(page, (view) => view.state.doc.length - 5, null);
				await page.evaluate(async ({ artifactId, end }) => {
					const { recordDocActivity } = await import('/src/lib/docPresence.ts');
					recordDocActivity({ type: 'doc_activity', artifact_id: artifactId, thread_id: 'room-reader', agent: 'Reader', kind: 'read', span: { from: end, to: end + 1 }, comment_id: null, revision: null, at: new Date().toISOString() });
				}, { artifactId: doc.artifactId, end });
				await expect(page.locator('[data-doc-activity-pill][data-direction="below"]')).toBeVisible();
				await expect(page.locator('.doc')).toHaveAttribute('data-notice-below', '');
				const actualBothRoom = await page.locator('.doc-main .cm-scroller').first().evaluate((node) => getComputedStyle(node).scrollPaddingBottom);
				expect(actualBothRoom, 'both real notices receive their original room after recovery').toBe(before.scroll.both);
				await page.screenshot({ path: path.join(out, `room-${surface}-real-both.png`) });
			} finally { fs.chmodSync(folder, 0o755); fs.chmodSync(doc.docPath, 0o644); }
		});
	});
}
