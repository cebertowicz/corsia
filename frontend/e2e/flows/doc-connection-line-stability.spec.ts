import { test } from '../support/test';
import { expect } from '@playwright/test';
import { openLiveDocument, routeLiveSocket, seedLiveDocument, typeAtDocumentEnd } from '../support/liveDocument';

/**
 * A person typing in an open document while its connection is down keeps one line in the document header and
 * one page position, and one delete gives back exactly what they selected (UX32). The device copy saves on
 * every keystroke, and the disconnected line used to follow that flag in wording and in height, so the line
 * and the whole document moved on every keystroke.
 */
type Hold = { headerHeights: number[]; editorTops: number[]; scrolls: number[]; texts: number[] };

const SAMPLER = () => {
	const w = window as unknown as { __hold?: Hold };
	w.__hold = { headerHeights: [], editorTops: [], scrolls: [], texts: [] };
	const grab = () => {
		const line = document.querySelector('.document-header .live-line');
		const body = document.querySelector('.cm-editor') as HTMLElement | null;
		const scroller = document.querySelector('.cm-scroller') as HTMLElement | null;
		w.__hold!.headerHeights.push(line ? Math.round(line.getBoundingClientRect().height) : 0);
		w.__hold!.editorTops.push(body ? Math.round(body.getBoundingClientRect().top) : -1);
		w.__hold!.scrolls.push(scroller ? Math.round(scroller.scrollTop) : -1);
		w.__hold!.texts.push((document.querySelector('.cm-content')?.textContent ?? '').length);
	};
	window.setInterval(grab, 50);
	grab();
};

const hold = () => (window as unknown as { __hold?: Hold }).__hold!;
const scrollTop = () => Math.round((document.querySelector('.cm-scroller') as HTMLElement | null)?.scrollTop ?? -1);

for (const [width, height, project] of [[1440, 960, 'chromium-desktop'], [393, 852, 'chromium-mobile']] as const) {
	test(`@surface:live-document the connection line holds still while a person types through an outage at ${width}`, async ({ browser, request }, testInfo) => {
		test.skip(testInfo.project.name !== project, 'Run each layout in its matching browser mode.');
		test.setTimeout(180_000);
		const stamp = `${width}-${Date.now()}`;
		const seeded = await seedLiveDocument(request, `line-hold-${stamp}`, `# Line hold ${stamp}\n\nfirst line of the document\nsecond line of the document\nthird line of the document\n`);
		const context = await browser.newContext({ viewport: { width, height } });
		try {
			const link = await routeLiveSocket(context);
			const page = await context.newPage();
			await openLiveDocument(page, seeded);
			await typeAtDocumentEnd(page, '\ntyped before the outage');
			await link.cut();
			await expect(page.getByText(/Disconnected/).first()).toBeVisible({ timeout: 20_000 });
			// The line and everything beside it settle before the measurements begin.
			await page.waitForTimeout(3000);
			await page.evaluate(SAMPLER);

			for (let line = 0; line < 6; line++) await typeAtDocumentEnd(page, `\ntyped through the outage ${line}`);
			const typedSamples = (await page.evaluate(hold)).texts.length;
			// A selection made while the line is up, then one delete of it.
			const editor = page.locator('.cm-content');
			await editor.click();
			await page.keyboard.press('ControlOrMeta+Home');
			for (let step = 0; step < 4; step++) await page.keyboard.press('Shift+ArrowDown');
			const selected = (await page.evaluate(() => window.getSelection()?.toString() ?? '')).length;
			const beforeScroll = await page.evaluate(scrollTop);
			const beforeDelete = (await page.locator('.cm-content').textContent())!.length;
			await page.keyboard.press('Backspace');
			await page.waitForTimeout(1000);
			const afterDelete = (await page.locator('.cm-content').textContent())!.length;
			const afterScroll = await page.evaluate(scrollTop);

			const samples = await page.evaluate(hold);
			expect([...new Set(samples.headerHeights)]).toHaveLength(1);
			expect([...new Set(samples.editorTops)]).toHaveLength(1);
			expect(afterScroll).toBe(beforeScroll);
			// While typing, the text only ever grew: nothing was lost under the person.
			for (const [index, length] of samples.texts.slice(1, typedSamples).entries()) {
				expect(length).toBeGreaterThanOrEqual(samples.texts[index]);
			}
			// The one delete gave back what was selected and nothing else.
			expect(beforeDelete - afterDelete).toBeLessThanOrEqual(selected + 1);
			link.restore();
		} finally {
			await context.close();
		}
	});
}

type Trace = { at: number; height: number; top: number }[];
const TRACER = () => {
	const w = window as unknown as { __trace?: Trace };
	w.__trace = [];
	const grab = () => {
		const line = document.querySelector('.document-header .live-line');
		const body = document.querySelector('.cm-editor') as HTMLElement | null;
		w.__trace!.push({ at: performance.now(), height: line ? Math.round(line.getBoundingClientRect().height) : 0, top: body ? Math.round(body.getBoundingClientRect().top) : -1 });
	};
	window.setInterval(grab, 25);
	grab();
};
const trace = () => (window as unknown as { __trace?: Trace }).__trace!;

/** DocLiveStatus's CONNECTION_LINE_MIN_MS: how long a connection wording stays once it shows. */
const LINE_MIN_MS = 2000;
for (const [width, height, project] of [[1440, 960, 'chromium-desktop'], [393, 852, 'chromium-mobile']] as const) {
	test(`@surface:live-document a short outage keeps the connection line for its minimum time at ${width}`, async ({ browser, request }, testInfo) => {
		test.skip(testInfo.project.name !== project, 'Run each layout in its matching browser mode.');
		test.setTimeout(120_000);
		const stamp = `${width}-${Date.now()}`;
		const seeded = await seedLiveDocument(request, `line-short-${stamp}`, `# Line short ${stamp}\n\nfirst line of the document\n`);
		const context = await browser.newContext({ viewport: { width, height } });
		try {
			const link = await routeLiveSocket(context);
			const page = await context.newPage();
			await openLiveDocument(page, seeded);
			await page.waitForTimeout(1000);
			await page.evaluate(TRACER);
			// The socket is cut and allowed straight back: the client's own first retry brings it back, well inside the minimum.
			await link.cut();
			link.restore();
			await expect.poll(async () => (await page.evaluate(trace)).some(sample => sample.height > 0), { timeout: 20_000 }).toBe(true);
			await expect.poll(async () => {
				const samples = await page.evaluate(trace);
				return samples.length > 0 && samples[samples.length - 1].height === 0 && samples.some(sample => sample.height > 0);
			}, { timeout: 20_000 }).toBe(true);
			await page.waitForTimeout(500);
			const samples = await page.evaluate(trace);
			const first = samples.findIndex(sample => sample.height > 0);
			const last = samples.findLastIndex(sample => sample.height > 0);
			// Every sample between the line's first and last sighting shows it: it did not flicker.
			expect(samples.slice(first, last + 1).every(sample => sample.height > 0)).toBe(true);
			expect(samples[last].at - samples[first].at).toBeGreaterThanOrEqual(LINE_MIN_MS - 100);
		} finally {
			await context.close();
		}
	});
}
