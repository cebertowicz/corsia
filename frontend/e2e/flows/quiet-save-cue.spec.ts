import { test as base } from '../support/test';
import { expect, type Page, type TestInfo } from '@playwright/test';
import { cueSamples, expectQuietSave, expectTextOnlyCue, observeSaveCue, proveSaveCue, routeDocumentSaves } from '../support/docSaveCue';
import { openFilesButton } from '../support/documentBar';
import { openLiveDocument, seedLiveDocument, serverText, typeAtDocumentEnd } from '../support/liveDocument';

// Playwright's standard video option is worker-scoped. This fixture sets the
// recording dimensions before each context opens, preserving native-size frames.
const test = base.extend({
	context: async ({ browser, baseURL }, use, info) => {
		const width = info.title.includes('393') ? 393 : 1440;
		const size = { width, height: width === 393 ? 852 : 960 };
		const context = await browser.newContext({ baseURL, viewport: size,
			recordVideo: { dir: info.outputPath('recordings'), size } });
		await use(context);
		const videos = context.pages().map(page => page.video()).filter(video => video !== null);
		await context.close();
		for (const video of videos) await info.attach('video', { path: await video.path(), contentType: 'video/webm' });
	},
});

async function evidence(page: Page, info: TestInfo, name: string) {
	await info.attach(`${name}-frames`, { body: JSON.stringify(await cueSamples(page), null, 2), contentType: 'application/json' });
	await page.screenshot({ path: info.outputPath(`${name}.png`), fullPage: true });
}
async function assertStamp(page: Page) {
	if (process.env.CORSIA_E2E_EXPECTED_HEAD) {
		await expect(page.locator('.version-overlay')).toContainText(process.env.CORSIA_E2E_EXPECTED_HEAD.slice(0, 7));
	}
}

for (const width of [1440, 393]) for (const theme of ['light', 'dark'] as const) test.describe(`${width} ${theme}`, () => {
	// Both journeys use the context's native recording dimensions.
	test(`quiet save slow typing ${width} ${theme}`, async ({ page, request, context }, info) => {
		await page.setViewportSize({ width, height: width === 1440 ? 960 : 852 });
		await page.addInitScript(value => localStorage.setItem('corsia_theme', value), theme);
		const link = await routeDocumentSaves(context, 1500);
		const fixture = await seedLiveDocument(request, `quiet-slow-${width}-${theme}`, '# Writing with pauses\n\nA slow connection should explain itself.\n');
		await openLiveDocument(page, fixture);
		await assertStamp(page);
		if (width === 1440) await expect(page.locator('.chat-col')).toBeVisible();
		await observeSaveCue(page);
		await typeAtDocumentEnd(page, ' First thought.');
		await expect.poll(() => link.starts).toBe(1);
		await expectTextOnlyCue(page, 'Saving…');
		await expect(page.getByText('Saving…', { exact: true })).toBeVisible();
		await page.keyboard.type(' And a second thought.');
		await expect(page.getByText('Saving…', { exact: true })).toBeVisible();
		await expect.poll(() => link.starts).toBeGreaterThanOrEqual(2);
		await expect(page.getByText('Saving…', { exact: true })).toBeVisible();
		await expect(page.getByText('✓ Saved', { exact: true })).toBeVisible();
		await expectTextOnlyCue(page, '✓ Saved');
		await expect.poll(() => serverText(request, fixture)).toContain('And a second thought.');
		const frames = await cueSamples(page);
		const firstSaving = frames.findIndex(frame => frame.cue === 'Saving…' && frame.visible);
		const firstSaved = frames.findIndex(frame => frame.cue === '✓ Saved' && frame.visible);
		expect(firstSaving).toBeGreaterThan(0); expect(firstSaved).toBeGreaterThan(firstSaving);
		expect(frames.slice(firstSaving, firstSaved).every(frame => frame.cue === 'Saving…' && frame.visible)).toBe(true);
		await evidence(page, info, `slow-${width}-${theme}`);

	});
	test(`quiet save reconnect ${width} ${theme}`, async ({ page, request, context }, info) => {
		await page.setViewportSize({ width, height: width === 1440 ? 960 : 852 });
		await page.addInitScript(value => localStorage.setItem('corsia_theme', value), theme);
		const link = await routeDocumentSaves(context, 30);
		const fixture = await seedLiveDocument(request, `quiet-reconnect-${width}-${theme}`, '# Reconnect confirmation\n\nWriting stays here while the connection returns.\n');
		await openLiveDocument(page, fixture); await assertStamp(page);
		if (width === 1440) await expect(page.locator('.chat-col')).toBeVisible();
		await proveSaveCue(page, link, () => typeAtDocumentEnd(page, ' Before disconnect.'));
		await observeSaveCue(page);
		await link.cut();
		await typeAtDocumentEnd(page, ' An offline thought.');
		await expect(page.getByText(/Disconnected/).first()).toBeVisible();
		await expect.poll(async () => {
			const source = '/src/lib/stores/docSaveQueue.ts';
			return page.evaluate(async source => {
				const { docSaveActivities } = await import(/* @vite-ignore */ source);
				let owed = false;
				const stop = docSaveActivities.subscribe((all: any) => { owed = all['live-tab']?.confirmationOwed ?? false; });
				stop();
				return owed;
			}, source);
		}).toBe(true);
		await expect(page.locator('.bar-save')).toHaveCount(0);
		link.restore();
		await expect(page.getByText('✓ Saved', { exact: true })).toBeVisible({ timeout: 20_000 });
		await expect.poll(() => serverText(request, fixture)).toContain('An offline thought.');
		await expectTextOnlyCue(page, '✓ Saved');
		const frames = await cueSamples(page);
		expect(frames.filter(frame => frame.disconnected && frame.visible)).toEqual([]);
		expect(frames.some(frame => frame.cue === '✓ Saved' && frame.visible)).toBe(true);
		await evidence(page, info, `reconnect-${width}-${theme}`);
	});
});

test('quiet save narrow Reload precedence 393 component layout', async ({ page, request }, info) => {
	await page.setViewportSize({ width: 393, height: 852 });
	const fixture = await seedLiveDocument(request, 'quiet-reload-layout', '# Reload takes precedence\n\nSnapshot header layout fixture.\n');
	await openLiveDocument(page, fixture); await assertStamp(page);
	// Live sessions intentionally suppress Reload. Mount the snapshot status component
	// inside the real canvas: its container-query precedence needs browser layout, not jsdom.
	await page.evaluate(async () => {
		const svelte = '/node_modules/.vite/deps/svelte.js';
		const component = '/src/lib/components/DocViewerStatus.svelte';
		const { mount } = await import(/* @vite-ignore */ svelte);
		const { default: Status } = await import(/* @vite-ignore */ component);
		const original = document.querySelector<HTMLElement>('.document-header')!;
		original.style.display = 'none';
		const target = document.createElement('div'); original.after(target);
		mount(Status, { target, props: { ready: true, stale: true, readonly: false,
			saveStatus: 'saving', commentCount: 1, artifactId: null,
			targetInstanceId: null, freshness: null, onOpenComments: () => {} } });
	});
	await expect(page.getByRole('button', { name: 'File changed · Reload' })).toBeVisible();
	await expect(page.getByText('Saving…', { exact: true })).toHaveCount(1);
	await expect(page.getByText('Saving…', { exact: true })).not.toBeVisible();
	await evidence(page, info, 'narrow-reload-component-393');
});

for (const width of [1440, 393]) test(`quiet save untouched document left before its opening sync is acked ${width}`, async ({ page, request, context }, info) => {
	await page.setViewportSize({ width, height: width === 1440 ? 960 : 852 });
	const link = await routeDocumentSaves(context);
	const other = await seedLiveDocument(request, `quiet-beside-${width}`, '# The other document\n\nSomewhere to go.\n');
	const fixture = await seedLiveDocument(request, `quiet-untouched-${width}`, '# Only looked at\n\nNobody types here at first.\n');
	link.hold({ opening: true });
	await openLiveDocument(page, fixture, fixture.body, [other]); await assertStamp(page);
	await expect.poll(() => link.heldAcks).toBeGreaterThan(0);
	await observeSaveCue(page);
	const samplesFor = async (ms: number) => {
		const from = (await cueSamples(page)).at(-1)!.at;
		await expect.poll(async () => (await cueSamples(page)).at(-1)!.at - from, { timeout: 20_000 }).toBeGreaterThan(ms);
	};
	// A wide window switches documents in the tab strip, a phone in the sheet behind the document's name.
	const show = async (fileName: string) => {
		if (width === 1440) return page.getByRole('tab', { name: fileName }).click();
		await openFilesButton(page, 2).click();
		await page.getByRole('dialog', { name: 'Open side panel items' }).getByRole('button', { name: fileName, exact: true }).click();
	};
	await show(other.fileName);
	await expect(page.locator('.cm-content')).toContainText('Somewhere to go.');
	await samplesFor(1_000); // past the notice window, so a save sent on leaving would say so on return
	await show(fixture.fileName);
	await expect(page.locator('.cm-content')).toContainText('Nobody types here at first.');
	await samplesFor(1_000);
	await evidence(page, info, `untouched-${width}`);
	await expectQuietSave(page);
	expect(link.starts, 'no save was sent for a document nobody edited').toBe(0);
	// The first keystroke still saves, and says so while its reply is held.
	await typeAtDocumentEnd(page, ' Now typed.');
	await expectTextOnlyCue(page, 'Saving…');
	link.release();
	await expect.poll(() => serverText(request, fixture)).toContain('Now typed.');
	await expect(page.locator('.bar-save')).toHaveCount(0, { timeout: 20_000 });
});

test('quiet save ordinary fast pause 1440', async ({ page, request, context }, info) => {
	await page.setViewportSize({ width: 1440, height: 960 });
	const link = await routeDocumentSaves(context);
	const fixture = await seedLiveDocument(request, 'quiet-fast', '# A quiet writing pause\n\nThe header stays still.\n');
	await openLiveDocument(page, fixture); await assertStamp(page);
	// Prove the selector in a slow save, then reset samples before the quiet episode.
	await proveSaveCue(page, link, () => typeAtDocumentEnd(page, ' Slow proof.'));
	await observeSaveCue(page);
	// "Fast" means the save settles inside the 400 ms notice window (docSaveGhost EPISODE_NOTICE_MS); a save that takes
	// longer is meant to say "Saving…". The real server's reply time depends on host load, so the page's clock is held
	// while the real save round-trips, and moves only after the save has settled: the cue timer cannot fire early.
	await page.clock.install();
	await page.clock.pauseAt(new Date(Date.now() + 1_000));
	await typeAtDocumentEnd(page, ' A quick addition.');
	await page.clock.runFor(800); // past the 700 ms save debounce, short of the notice window
	await expect.poll(() => serverText(request, fixture)).toContain('A quick addition.');
	await expect.poll(() => page.evaluate(async source => {
		const { docSaveActivities } = await import(/* @vite-ignore */ source);
		let busy = true;
		const stop = docSaveActivities.subscribe((all: any) => { busy = Object.values(all).some((a: any) => a.writeInFlight || a.resaveQueued); });
		stop();
		return busy;
	}, '/src/lib/stores/docSaveQueue.ts')).toBe(false);
	await page.clock.runFor(3_000); // past the notice window and the saved badge's lifetime
	await expectQuietSave(page);
	await evidence(page, info, 'fast-1440');
});
