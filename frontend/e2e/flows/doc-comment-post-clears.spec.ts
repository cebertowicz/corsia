import { test } from '../support/test';
import { expect, type Page } from '@playwright/test';
import { openLiveDocument, seedLiveDocument } from '../support/liveDocument';
import { beginComment } from '../support/liveCommentProof';
import { longPressThenSelect } from '../support/tableCells';

const first = 'Volunteers meet at the north gate';
const passages = ['Lunch by the creek', 'Bring a water bottle', 'Tools are in the shed', 'Meet at the trailhead', 'Wear sturdy shoes', 'The path is open'];
const body = `# Trail day\n\n${first} at eight.\n\n${passages.join('.\n\n')}.\n`;
const box = (page: Page) => page.locator('.composer:has(textarea[placeholder="Comment, or @ to tag an agent"])');
const field = (page: Page) => box(page).getByPlaceholder('Comment, or @ to tag an agent');
const submit = (page: Page) => box(page).getByRole('button', { name: 'Comment', exact: true });
const content = (page: Page) => page.locator('.doc .cm-content');

/** Pick a whole visible line whose drag and endpoints are outside the open popover. */
async function selectVisiblePassage(page: Page): Promise<void> {
	await expect(content(page), 'document editor').toHaveCount(1);
	const geometry = await content(page).evaluate((root, choices) => {
		const pop = document.querySelector('[data-popover]')?.getBoundingClientRect();
		const rect = (r: DOMRect | undefined) => r && ({ x: r.x, y: r.y, width: r.width, height: r.height });
		const candidates = choices.map(text => {
			const line = Array.from(root.querySelectorAll('.cm-line')).find(el => el.textContent?.trim() === `${text}.`);
			const node = line?.firstChild;
			if (!node || node.nodeType !== Node.TEXT_NODE) return { text, reason: 'no text node' };
			const range = document.createRange(); range.setStart(node, 0); range.setEnd(node, text.length);
			const rects = Array.from(range.getClientRects());
			if (rects.length !== 1) return { text, reason: 'wrapped', rects: rects.map(rect) };
			const r = rects[0], y = r.top + r.height / 2, start = { x: r.left + 1, y }, end = { x: r.right - 1, y };
			const inside = [start, end].map(p => !!document.elementFromPoint(p.x, p.y) && root.contains(document.elementFromPoint(p.x, p.y)));
			const intersects = !!pop && r.left < pop.right && r.right > pop.left && r.top < pop.bottom && r.bottom > pop.top;
			return { text, line: rect(r), start, end, inside, intersects, visible: r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight };
		});
		return { popover: rect(pop), editor: rect(root.getBoundingClientRect()), candidates };
	}, passages);
	const chosen = geometry.candidates.find(c => 'start' in c && c.visible && !c.intersects && c.inside?.every(Boolean));
	expect(chosen, `No unobstructed line and editor endpoints: ${JSON.stringify(geometry)}`).toBeDefined();
	if (!chosen || !('start' in chosen) || !chosen.start || !chosen.end) throw new Error(`No selectable line: ${JSON.stringify(geometry)}`);
	expect(chosen.inside, `drag endpoints must hit editor: ${JSON.stringify(geometry)}`).toEqual([true, true]);
	await page.mouse.move(chosen.start.x, chosen.start.y); await page.mouse.down();
	await page.mouse.move(chosen.end.x, chosen.end.y, { steps: 12 }); await page.mouse.up();
	await expect.poll(() => page.evaluate(() => document.getSelection()?.toString() ?? '')).toBe(chosen.text);
	const offer = page.locator('.sel-comment'); await expect(offer).toHaveCount(1); await offer.click();
}

async function phonePassage(page: Page): Promise<void> {
	await expect(content(page), 'phone document editor').toHaveCount(1);
	await longPressThenSelect(content(page), passages[0]);
	const offer = page.locator('.sel-comment'); await expect(offer).toHaveCount(1); await offer.click();
}

for (const width of [1440, 393]) {
	test(`a posted document comment clears and a failed one stays at ${width}px`, async ({ page, request }, info) => {
		test.skip(info.project.name !== 'chromium-desktop');
		await page.setViewportSize({ width, height: 900 });
		const doc = await seedLiveDocument(request, `posted-comment-clear-${width}`, body);
		await openLiveDocument(page, doc);
		await beginComment(page, first, 'Bring spare gloves');
		await expect(box(page), 'first comment composer').toHaveCount(1);
		await expect(field(page), 'first comment field').toHaveCount(1);
		await expect(submit(page), 'first comment submit').toHaveCount(1);
		const posted = page.waitForResponse(response => response.request().method() === 'POST' && response.url().includes(`/api/artifacts/${doc.artifactId}/comments`) && response.ok());
		const started = Date.now(); await submit(page).click(); await posted;
		await expect(field(page), 'posted composer closes').toHaveCount(0);
		console.log(`UNHELD_TIMING width=${width} post-to-closed-ms=${Date.now() - started}`);
		if (width === 393) {
			const sheet = page.getByRole('dialog', { name: 'Document comments' });
			await expect(sheet).toHaveCount(1);
			const close = sheet.getByRole('button', { name: 'Close', exact: true });
			await expect(close).toHaveCount(1); await close.click(); await expect(sheet).toBeHidden();
			await expect(page.locator('.drawer-backdrop')).toBeHidden();
			await phonePassage(page);
		} else await selectVisiblePassage(page);
		await expect(box(page), 'next comment composer').toHaveCount(1);
		await expect(field(page), 'next comment field').toHaveCount(1);
		await expect(field(page)).toHaveValue('');
		await field(page).fill('Keep this failed comment');
		await page.route(`**/api/artifacts/${doc.artifactId}/comments*`, route => route.request().method() === 'POST'
			? route.fulfill({ status: 400, contentType: 'application/json', body: JSON.stringify({ detail: 'Test refusal' }) }) : route.continue());
		await expect(submit(page), 'failed comment submit').toHaveCount(1); await submit(page).click();
		await expect(field(page)).toHaveValue('Keep this failed comment');
		const failure = box(page).getByText(/Couldn’t post the comment/);
		await expect(failure, 'failure message').toHaveCount(1); await expect(failure).toBeVisible();
	});
}

for (const width of [1440, 393]) {
	test(`a held post keeps the next selection separate at ${width}px`, async ({ page, request }, info) => {
		test.skip(info.project.name !== 'chromium-desktop');
		await page.setViewportSize({ width, height: 900 });
		const doc = await seedLiveDocument(request, `held-comment-clear-${width}`, body);
		await openLiveDocument(page, doc);
		let release!: () => void, arrived!: () => void;
		const gate = new Promise<void>(resolve => { release = resolve; });
		const held = new Promise<void>(resolve => { arrived = resolve; });
		await page.route(`**/api/artifacts/${doc.artifactId}/comments*`, async route => {
			if (route.request().method() !== 'POST') return route.continue();
			const response = await route.fetch(); arrived(); await gate; await route.fulfill({ response });
		});
		await beginComment(page, first, 'Bring spare gloves');
		await expect(box(page), 'held comment composer').toHaveCount(1);
		await expect(field(page), 'held comment field').toHaveCount(1);
		await expect(submit(page), 'held comment submit').toHaveCount(1);
		const posted = page.waitForResponse(response => response.request().method() === 'POST' && response.url().includes(`/api/artifacts/${doc.artifactId}/comments`) && response.ok());
		try {
			await submit(page).click(); await held;
			if (width === 393) {
				// The modal sheet blocks document selection while posting; the selection race is desktop-only.
				const sheet = page.getByRole('dialog', { name: 'Document comments' });
				await expect(sheet).toHaveCount(1); await expect(sheet).toBeVisible();
				const backdrop = page.locator('.drawer-backdrop'); await expect(backdrop).toHaveCount(1); await expect(backdrop).toBeVisible();
				const blocked = await content(page).evaluate(root => {
					const r = root.getBoundingClientRect();
					const hit = document.elementFromPoint(r.left + r.width / 2, r.top + Math.min(r.height / 2, 50));
					return { hit: hit?.outerHTML.slice(0, 200), insideEditor: !!hit && root.contains(hit) };
				});
				expect(blocked.insideEditor, `sheet blocks the editor: ${JSON.stringify(blocked)}`).toBe(false);
			} else {
				await selectVisiblePassage(page);
				await expect(box(page), 'new comment composer').toHaveCount(1);
				await expect(field(page), 'new comment field').toHaveCount(1);
				await expect(field(page)).toHaveValue(''); await field(page).fill('Another comment');
			}
		} finally { release(); }
		await posted;
		if (width === 1440) {
			await expect(field(page), 'new comment remains open').toHaveCount(1);
			await expect(field(page)).toHaveValue('Another comment');
		}
	});
}
