import fs from 'node:fs';
import { expect } from '@playwright/test';
import { test } from '../support/test';
import { editorText, inEditorView } from '../support/liveDocument';
import { closeComments, openComments, showAllThreads } from '../support/commentDrawer';
import { enterDocumentEdit } from '../support/documentReading';
import {
	ABOVE, BODY, KEPT, KEPT_ALL, KINDS, OUTSIDE, RETRY_ALL, RETRY_ONE, type Sample,
	appendWhenLanded, cardOnItsWords, count, placeChange, recordReopened, refuseAcceptance, report, settled, setup, startSampling, stopSampling,
} from '../support/failedAccept';

/**
 * An accept whose text reaches the document but whose acceptance cannot be saved. A trigger on the isolated
 * database refuses the decision write. Either the text goes back, without the page moving, or, when the file
 * changed in between, it stays and each affected card says so.
 */
for (const editing of ['live', 'plain'] as const) {
	for (const { kind, index, marker } of KINDS) {
		test(`@flow:document-suggestions a failed accept puts the ${kind} back (${editing})`, async ({ page, request }, info) => {
			test.setTimeout(120_000);
			const doc = await setup(page, request, info, editing);
			const id = doc.ids[index];
			await openComments(page);
			await showAllThreads(doc.drawer);
			await placeChange(page);
			await inEditorView(page, (view, above) => {
				const from = view.state.doc.toString().indexOf(above) + 4;
				view.dispatch({ selection: { anchor: from, head: from + 4 } });
				if (window.innerWidth > 768) view.focus();
			}, ABOVE);
			await doc.accept(id).scrollIntoViewIfNeeded();
			await settled(page);
			await doc.shot(`${kind}-1-before`);
			try {
				refuseAcceptance(true);
				await startSampling(page, marker);
				await doc.accept(id).click();
				const samples = await stopSampling(page);
				await doc.shot(`${kind}-2-after`);
				const before = samples[0];
				const landed = samples.findIndex((sample) => sample.has);
				const gone = samples.findIndex((sample, i) => landed >= 0 && i > landed && !sample.has);
				const shown = samples.findIndex((sample) => sample.error);
				const distinct = (key: keyof Sample) => [...new Set(samples.map((sample) => sample[key]))];
				const ms = (i: number) => i < 0 ? null : Math.round(samples[i].t - before.t);
				report(`main ${kind} ${editing} ${doc.width}`, {
					frames: samples.length, landedMs: ms(landed), goneMs: ms(gone), errorMs: ms(shown), error: samples[shown]?.error,
					commentsClosedMs: ms(samples.findIndex((sample) => !sample.list)),
					framesWithText: samples.filter((sample) => sample.has).length, top: distinct('top'), scroll: distinct('scroll'), sel: distinct('sel'), domSel: distinct('domSel'),
					arrivalsAfterGone: gone < 0 ? null : [...new Set(samples.slice(gone).map((sample) => `${sample.arrivals}:${sample.marks}`))],
				});
				// Beside a missing error, say what the comments hold once they are opened again.
				if (shown < 0) await recordReopened(page, doc, id, marker, `main ${kind} ${editing} ${doc.width}`, `${kind}-2b-reopened`);
				expect.soft(samples[shown]?.error, 'the card says it could not accept').toBe(RETRY_ONE);
				expect.soft(samples.findIndex((sample) => !sample.list), 'the comments stay open in every frame').toBe(-1);
				expect.soft(landed, 'the text landed on screen first').toBeGreaterThanOrEqual(0);
				expect.soft(gone, 'the text went back').toBeGreaterThanOrEqual(0);
				expect.soft(shown >= 0 && !samples[shown].has, 'the error does not show while the text is still there').toBe(true);
				expect.soft(gone >= 0 && shown >= 0 && Math.abs(samples[shown].t - samples[gone].t) < 1000, 'the error shows as the text goes back').toBe(true);
				expect.soft(distinct('top'), 'the line above keeps its screen position in every frame').toEqual([before.top]);
				expect.soft(distinct('scroll'), 'the scroll position holds in every frame').toEqual([before.scroll]);
				expect.soft(distinct('sel'), 'the selection holds in every frame').toEqual([before.sel]);
				if (gone >= 0) expect.soft(samples.slice(gone).filter((sample) => sample.arrivals).length, 'nothing is marked as arriving once the text is gone').toBe(0);
				await expect.soft(page.locator('.cm-presence-arrival')).toHaveCount(0);
				expect.soft(await editorText(page), 'the page is as it was').toBe(BODY);
				expect.soft(await doc.storedText(), 'the file is as it was').toBe(BODY);
				await cardOnItsWords(page, doc, index);
				await doc.shot(`${kind}-3-card`);

				// Undo: first prove it works on something typed, then press it once more for anything the accept left.
				await closeComments(page);
				await enterDocumentEdit(page);
				await doc.editor.focus();
				// The editor picks its keys from the platform the page reports, which an emulated phone changes.
				const mod = await page.evaluate(() => /Mac|iPhone|iPad/.test(navigator.platform) ? 'Meta' : 'Control');
				await page.keyboard.press(`${mod}+End`);
				await page.keyboard.type(' zz');
				await expect.poll(() => editorText(page)).toContain(' zz');
				await page.keyboard.press(`${mod}+z`);
				await expect.configure({ soft: true }).poll(() => editorText(page), { message: 'undo takes back typing' }).not.toContain(' zz');
				await page.keyboard.press(`${mod}+z`);
				await page.keyboard.press(`${mod}+End`);
				await page.keyboard.type('saved after undo');
				await expect.poll(doc.storedText, { timeout: 15_000 }).toContain('saved after undo');
				const undone = { page: await editorText(page), file: await doc.storedText() };
				report(`undo ${kind} ${editing} ${doc.width}`, { page: count(undone.page, marker), file: count(undone.file, marker) });
				expect.soft(count(undone.page, marker), 'undo does not bring the refused text back to the page').toBe(0);
				expect.soft(count(undone.file, marker), 'undo does not bring the refused text back to the file').toBe(0);
			} finally {
				refuseAcceptance(false);
			}
			await openComments(page);
			await doc.accept(id).click();
			await expect.poll(async () => count(await doc.storedText(), marker), { timeout: 20_000 }).toBeGreaterThan(0);
			await expect.poll(async () => count(await editorText(page), marker)).toBeGreaterThan(0);
			// Beside the failure, say whether an accept that works leaves the comments open.
			report(`retry comments ${kind} ${editing} ${doc.width}`, { open: await doc.row(doc.ids[2]).isVisible() });
			await openComments(page);
			await expect(doc.accept(id)).toHaveCount(0);
			const again = { page: count(await editorText(page), marker), file: count(await doc.storedText(), marker) };
			report(`retry ${kind} ${editing} ${doc.width}`, again);
			expect.soft(again, 'the next Accept puts the text in exactly once').toEqual({ page: 1, file: 1 });
			await doc.shot(`${kind}-4-accepted`);
		});

		test(`@flow:document-suggestions a changed file keeps the ${kind} and says so (${editing})`, async ({ page, request }, info) => {
			test.setTimeout(120_000);
			const doc = await setup(page, request, info, editing);
			const id = doc.ids[index];
			await openComments(page);
			await placeChange(page);
			const error = doc.row(id).locator('.ct-decision-error');
			const counts = async () => {
				const [shown, file] = [await editorText(page), await doc.storedText()];
				return { pageText: count(shown, marker), pageOutside: count(shown, OUTSIDE), fileText: count(file, marker), fileOutside: count(file, OUTSIDE) };
			};
			try {
				refuseAcceptance(true);
				await doc.accept(id).click();
				await appendWhenLanded(doc.docPath, [marker]);
				const untouched = await error.waitFor({ timeout: 15_000 }).then(() => true, () => false);
				report(`leftover shows ${kind} ${editing} ${doc.width}`, { withoutReopening: untouched });
				expect.soft(untouched, 'the card says it where the person pressed, without reopening the comments').toBe(true);
				if (!untouched) {
					await doc.shot(`${kind}-leftover-0-not-shown`);
					await recordReopened(page, doc, id, marker, `leftover ${kind} ${editing} ${doc.width}`, `${kind}-leftover-0b-reopened`);
				}
				await expect(error).toBeVisible();
				const words = await error.innerText();
				report(`leftover ${kind} ${editing} ${doc.width}`, { words });
				await doc.shot(`${kind}-leftover-1-card`);
				expect.soft(words.replace(/\s*Reference:[\s\S]*$/, ''), 'the card says what to do').toBe(KEPT);
				expect.soft(words, 'the card gives a reference').toMatch(/\nReference: \S+/);
				await expect.configure({ soft: true }).poll(counts, { message: 'the page re-reads the file', timeout: 15_000 }).toEqual({ pageText: 1, pageOutside: 1, fileText: 1, fileOutside: 1 });
				report(`leftover counts ${kind} ${editing} ${doc.width}`, await counts());
				const kept = fs.readFileSync(doc.docPath, 'utf8');
				const enabled = await doc.accept(id).isEnabled();
				if (enabled) {
					const answered = page.waitForResponse((response) => response.request().method() !== 'GET' && response.url().includes(id), { timeout: 20_000 });
					await doc.accept(id).click();
					report(`second accept ${kind} ${editing} ${doc.width}`, { status: (await answered).status() });
					await openComments(page);
					await expect(doc.accept(id)).toBeEnabled();
				}
				report(`second accept ${kind} ${editing} ${doc.width}`, { enabled, fileUnchanged: fs.readFileSync(doc.docPath, 'utf8') === kept });
				expect.soft(fs.readFileSync(doc.docPath, 'utf8'), 'a second Accept changes nothing in the file').toBe(kept);
				await doc.shot(`${kind}-leftover-2-second-accept`);
				await openComments(page);
				await doc.reject(id).click();
				await expect.configure({ soft: true }).poll(async () => { await openComments(page); return doc.reject(id).count(); }, { message: 'Reject closes the card' }).toBe(0);
				report(`rejected ${kind} ${editing} ${doc.width}`, await counts());
				expect.soft(await counts(), 'the text stays once').toEqual({ pageText: 1, pageOutside: 1, fileText: 1, fileOutside: 1 });
				await doc.shot(`${kind}-leftover-3-rejected`);
			} finally {
				refuseAcceptance(false);
			}
		});
	}

	for (const changed of [false, true]) {
		test(`@flow:document-suggestions a refused Approve ${changed ? 'over a changed file names the cards' : 'leaves the document'} (${editing})`, async ({ page, request }, info) => {
			test.setTimeout(120_000);
			const doc = await setup(page, request, info, editing, { ask: true });
			const ask = page.getByRole('region', { name: 'Review request' });
			const approve = ask.getByRole('button', { name: 'Approve', exact: true });
			await expect(approve).toBeVisible({ timeout: 20_000 });
			await closeComments(page);
			await placeChange(page);
			const name = changed ? 'all-leftover' : 'all-main';
			await doc.shot(`${name}-1-before`);
			try {
				refuseAcceptance(true);
				await approve.click();
				if (changed) await appendWhenLanded(doc.docPath, KINDS.map(({ marker }) => marker));
				const status = page.locator('.rb-status').filter({ hasText: /couldn’t|could not|applied/i });
				await expect(status).toBeVisible({ timeout: 30_000 });
				const words = await status.innerText();
				const reference = await page.locator('.reference').filter({ hasText: /^Reference: / }).allInnerTexts();
				report(`${name} ${editing} ${doc.width}`, { words, reference });
				await doc.shot(`${name}-2-after`);
				expect.soft(words).toBe(changed ? KEPT_ALL : RETRY_ALL);
				if (!changed) {
					await expect.configure({ soft: true }).poll(() => editorText(page), { message: 'the page is as it was' }).toBe(BODY);
					expect.soft(await doc.storedText(), 'the file is as it was').toBe(BODY);
					await openComments(page);
					for (const { index } of KINDS) await expect.soft(doc.accept(doc.ids[index])).toBeEnabled();
					await expect.soft(doc.drawer.locator('.ct-decision-error'), 'no card says the change is in the document').not.toContainText([KEPT]);
				} else {
					expect.soft(reference.length, 'the bar gives a reference').toBeGreaterThan(0);
					await openComments(page);
					for (const { kind, index, marker } of KINDS) {
						await expect.soft(doc.row(doc.ids[index]).locator('.ct-decision-error'), `the ${kind} card says so`).toContainText(KEPT);
						const [shown, file] = [await editorText(page), await doc.storedText()];
						report(`${name} counts ${kind} ${editing} ${doc.width}`, { page: count(shown, marker), file: count(file, marker), outside: count(file, OUTSIDE) });
						expect.soft([count(shown, marker), count(file, marker)], 'the accepted text is there once').toEqual([1, 1]);
					}
					await expect.soft(doc.row(doc.ids[2]), 'the remark card is there').toBeVisible();
					await expect.soft(doc.row(doc.ids[2]).locator('.ct-decision-error'), 'the unaffected card says nothing').toHaveCount(0);
				}
				await doc.shot(`${name}-3-comments`);
			} finally {
				refuseAcceptance(false);
			}
		});
	}
	test(`@flow:document-suggestions a refused Approve keeps open comments open (${editing})`, async ({ page, request }, info) => {
		test.setTimeout(120_000);
		const doc = await setup(page, request, info, editing, { ask: true });
		const approve = page.getByRole('region', { name: 'Review request' }).getByRole('button', { name: 'Approve', exact: true });
		await expect(approve).toBeVisible({ timeout: 20_000 });
		await openComments(page);
		const card = doc.row(doc.ids[2]);
		await expect(card).toBeVisible();
		// Where the open comments cover the request, a person cannot press Approve with them open.
		const pressable = await approve.click({ trial: true, timeout: 5_000 }).then(() => true, () => false);
		if (!pressable || !await card.isVisible()) {
			report(`all-open ${editing} ${doc.width}`, { pressable, commentsStayedForThePress: await card.isVisible() });
			await doc.shot('all-open-0-not-pressable');
			return;
		}
		try {
			refuseAcceptance(true);
			// A plain document reads its file again after the refusal; look once that read has answered.
			const read = editing === 'plain'
				? page.waitForResponse((response) => response.request().method() === 'GET' && response.url().includes('/api/files/content'), { timeout: 30_000 }).then(() => true, () => false)
				: Promise.resolve(null);
			await approve.click();
			await expect(page.locator('.rb-status').filter({ hasText: /couldn’t|could not|applied/i })).toBeVisible({ timeout: 30_000 });
			const readAgain = await read;
			await settled(page);
			report(`all-open ${editing} ${doc.width}`, { pressable, readAgain, open: await card.isVisible() });
			await doc.shot('all-open-1-after');
			await expect.soft(card, 'the comments are still open').toBeVisible();
		} finally {
			refuseAcceptance(false);
		}
	});
}
