import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { test } from '../support/test';
import { expect, type Page } from '@playwright/test';
import { raiseAsk } from '../support/reviewAsk';
import { addPersonStep } from '../support/personStep';
import { inEditorView } from '../support/liveDocument';
import { seedLoaded, openLoaded } from '../support/loadedComments';
import { seed, open, settled } from '../support/reviewFixtures';
import { enterDocumentEdit } from '../support/documentReading';

// The touch Comment button stays at the foot unless a control at the foot would be under it; then it sits just above that control.
// Each control is hit-tested at its centre and four corners: nothing the finger lands on may be the Comment holder's button.
test.use({ hasTouch: true, isMobile: true });

async function select(page: Page, words: string) {
	await inEditorView(page, (view, w) => {
		const at = view.state.doc.toString().indexOf(w);
		if (at < 0) throw new Error('passage missing');
		view.dispatch({ selection: { anchor: at, head: at + w.length }, effects: view.constructor.scrollIntoView(at, { y: 'center' }) });
	}, words);
	await expect(page.locator('.touch-comment-bar.offered .sel-comment')).toBeVisible();
	await settled(page);
}

/** What a finger lands on at the centre and near each corner of every visible element matching `selector`: the names of the points `cover` (the Comment button's holder) is on top of. */
async function coveredPoints(page: Page, selector: string, cover = '.touch-comment-bar'): Promise<{ controls: number; covered: string[] }> {
	return page.evaluate(({ selector: sel, cover: over }) => {
		const covered: string[] = [];
		let controls = 0;
		for (const el of document.querySelectorAll<HTMLElement>(sel)) {
			const r = el.getBoundingClientRect();
			if (r.width === 0 || r.height === 0 || getComputedStyle(el).visibility === 'hidden') continue;
			controls += 1;
			// The corner points sit 6px in along both sides: the controls are rounded, and a point outside the curve belongs to nothing of theirs.
			const label = (el.getAttribute('aria-label') || el.textContent || sel).trim().slice(0, 24);
			const points: Array<[string, number, number]> = [
				['centre', r.x + r.width / 2, r.y + r.height / 2], ['top-left', r.x + 6, r.y + 6], ['top-right', r.right - 6, r.y + 6],
				['bottom-left', r.x + 6, r.bottom - 6], ['bottom-right', r.right - 6, r.bottom - 6],
			];
			for (const [name, x, y] of points) if (document.elementFromPoint(x, y)?.closest(over)) covered.push(`${label}: ${name}`);
		}
		return { controls, covered };
	}, { selector, cover });
}

const holderBottom = (page: Page) => page.locator('.touch-comment-bar').evaluate((el) => getComputedStyle(el).bottom);
const WIDTHS = [393, 320];

for (const width of WIDTHS) {
	test(`Comment clears the person-step bar at ${width}`, async ({ page, request }) => {
		test.setTimeout(240_000);
		const doc = await seed(request, 'Rollout plan');
		addPersonStep(doc.threadId, doc.artifactId);
		await open(page, doc, 'phone', 'light');
		await page.setViewportSize({ width, height: 851 }); await settled(page);
		await expect(page.locator('[data-ask-card]')).toHaveCount(1);
		await select(page, 'Step 3:');
		const rest = await coveredPoints(page, '[data-ask-card] button');
		expect(rest.controls).toBeGreaterThan(1);
		expect(rest.covered).toEqual([]);
		await page.locator('[data-ask-card] .rb-dock-ask').click(); await settled(page);
		await select(page, 'Step 3:');
		expect((await coveredPoints(page, '[data-ask-card] button')).covered).toEqual([]);
	});
	test(`Comment clears the review ask bar at ${width}`, async ({ page, request }) => {
		test.setTimeout(240_000);
		const doc = await seed(request, 'Rollout plan');
		raiseAsk(doc.threadId, doc.artifactId, 'Check the rollout plan before the ring opens.');
		await open(page, doc, 'phone', 'light');
		await page.setViewportSize({ width, height: 851 }); await settled(page);
		await expect(page.locator('[data-ask-card]')).toHaveCount(1);
		await select(page, 'Step 3:');
		const rest = await coveredPoints(page, '[data-ask-card] button');
		expect(rest.controls).toBeGreaterThan(1);
		expect(rest.covered).toEqual([]);
		await page.locator('[data-ask-card] .rb-dock-ask').click(); await settled(page);
		await select(page, 'Step 3:');
		expect((await coveredPoints(page, '[data-ask-card] button')).covered).toEqual([]);
	});
	test(`Comment stays at the foot with no bar showing at ${width}`, async ({ page, request }) => {
		test.setTimeout(240_000);
		const doc = await seed(request, 'Rollout plan');
		await open(page, doc, 'phone', 'light');
		await page.setViewportSize({ width, height: 851 }); await settled(page);
		await select(page, 'Step 3:');
		expect(await holderBottom(page)).toBe('0px');
	});
	test(`Comment clears the jump pill at ${width}`, async ({ page, request }) => {
		test.setTimeout(240_000);
		const loaded = await seedLoaded(request, 'Rollout plan');
		await openLoaded(page, loaded, { width, height: 851, theme: 'light', touch: true, pane: 'open' });
		await select(page, 'Launch review');
		await expect(page.locator('[data-doc-jump] button')).toBeVisible();
		const jump = await coveredPoints(page, '[data-doc-jump] button');
		expect(jump.controls).toBe(1);
		expect(jump.covered).toEqual([]);
		// Where the jump pill is not under the button's width (393), the button does not move for it.
		const overlaps = await page.evaluate(() => {
			const a = document.querySelector('.touch-comment-bar .sel-comment')!.getBoundingClientRect(), b = document.querySelector('[data-doc-jump] button')!.getBoundingClientRect();
			return a.left < b.right && b.left < a.right;
		});
		if (!overlaps) expect(await holderBottom(page)).toBe('0px');
	});
}

// Where a document's text is saved from, by kind: a live one saves through its session, an instruction file through its own write.
const FOLDERS = {
	live: (threadId: string, workspace: string) => path.join(workspace, `cannot-save-${threadId}`),
	ordinary: (threadId: string, workspace: string) => {
		execFileSync('git', ['init', '-q', workspace]);
		return path.join(workspace, '.threads', threadId, 'skills', 'rollout', 'evals');
	},
};
for (const [kind, folderOf] of Object.entries(FOLDERS)) {
	for (const width of WIDTHS) {
		test(`A failed save covers nothing on the review ask bar of the ${kind} document at ${width}`, async ({ page, request }, info) => {
			test.setTimeout(240_000);
			let folder = '';
			const doc = await seed(request, 'Rollout plan', { folder: (threadId, workspace) => {
				folder = folderOf(threadId, workspace); fs.mkdirSync(folder, { recursive: true });
				return folder;
			} });
			raiseAsk(doc.threadId, doc.artifactId, 'Check the rollout plan before the ring opens.');
			await open(page, doc, 'phone', 'light');
			await page.setViewportSize({ width, height: 851 }); await settled(page);
			await expect(page.locator('[data-ask-card]')).toHaveCount(1);
			// An instruction file is saved into the file itself, a live one through a new file beside it.
			fs.chmodSync(doc.docPath, 0o444); fs.chmodSync(folder, 0o555);
			try {
				await enterDocumentEdit(page);
				await page.locator('.cm-content').first().click();
				await page.keyboard.type('Unsaved ');
				const box = page.locator('.save-error[role="alert"]');
				await expect(box).toBeVisible({ timeout: 30_000 });
				await settled(page);
				// The asker's line and both answers, then the box itself: nothing lies over either.
				const card = await coveredPoints(page, '[data-ask-card] button', '.save-error');
				expect(card.controls).toBeGreaterThan(2);
				expect(card.covered).toEqual([]);
				expect((await coveredPoints(page, '.save-error', '[data-ask-card]')).covered).toEqual([]);
				await select(page, 'Step 3:');
				await page.screenshot({ path: info.outputPath(`save-error-${kind}-${width}.png`) });
				expect((await coveredPoints(page, '.save-error, [data-ask-card] button')).covered).toEqual([]);
				expect((await coveredPoints(page, '.touch-comment-bar .sel-comment', '.save-error')).covered).toEqual([]);
				// The same air the button keeps above the ask card: it never touches the box.
				const gap = await page.evaluate(() => document.querySelector('.save-error')!.getBoundingClientRect().top - document.querySelector('.touch-comment-bar .sel-comment')!.getBoundingClientRect().bottom);
				expect(gap).toBeGreaterThanOrEqual(7.5);
			} finally {
				fs.chmodSync(folder, 0o755); fs.chmodSync(doc.docPath, 0o644);
			}
		});
	}
}
