import fs from 'node:fs';
import { createHash } from 'node:crypto';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { expect, type APIRequestContext, type Page, type TestInfo } from '@playwright/test';
import { openSuggestionDocument, type SeededReviewItem } from './docSuggestions';
import { editorText, inEditorView, watchLiveFrames } from './liveDocument';
import { isolatedDb } from './heldComments';
import { raiseAsk } from './reviewAsk';
import { openComments } from './commentDrawer';

/** The document, the forced failure and the page sampling that `doc-failed-accept.spec.ts` uses. */
export const RETRY_ONE = 'Couldn’t accept this suggestion. Try again.';
export const RETRY_ALL = 'Couldn’t accept the suggestions. Try again.';
export const KEPT = 'This change is already in the document, but the suggestion couldn’t be marked as accepted. Press Reject to close the suggestion. The document won’t change, but the suggestion’s author will see it as rejected.';
export const KEPT_ALL = 'Some suggestions couldn’t be marked as accepted. Open the comments to see which.';
export const OUTSIDE = 'A line appended from outside the app.';

const filler = (from: number, to: number) => Array.from({ length: to - from + 1 }, (_, i) => `Filler line ${from + i} keeps the page long.`).join('\n\n');
export const ABOVE = 'The line above the change stays put.';
export const BODY = [
	'---\nname: failed-accept\ndescription: A disposable guide.\n---',
	'# Guide',
	filler(1, 30),
	ABOVE,
	'The list starts here.',
	'The old gate stays shut.',
	'A neighbouring paragraph carries the remark.',
	filler(31, 60),
].join('\n\n') + '\n';

const INSERT = { quote: 'The list starts here.', replacement: '\nAn inserted entry arrives.', body: 'Add an entry.', insert_after: true };
const REPLACE = { quote: 'The old gate', replacement: 'The old gate and the new lock', body: 'Name the lock.' };
const REMARK = { quote: 'neighbouring paragraph', body: 'An ordinary remark.' };
const ITEMS: SeededReviewItem[] = [INSERT, REPLACE, REMARK];
export const KINDS = [
	{ kind: 'insert-after', index: 0, marker: 'An inserted entry arrives.' },
	{ kind: 'replacement', index: 1, marker: 'and the new lock' },
] as const;

export const count = (text: string, part: string) => text.split(part).length - 1;
export const report = (label: string, value: unknown) => console.log(`RESULT ${label} ${JSON.stringify(value)}`);

/** Refuses every acceptance, after about a second of work so the accepted text is on screen before it goes back. */
export function refuseAcceptance(on: boolean): void {
	const statements = on
		? [
			'CREATE TABLE e2e_slow(n INTEGER)',
			'INSERT INTO e2e_slow WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM r WHERE n<300) SELECT n FROM r',
			"CREATE TRIGGER e2e_refuse_accept BEFORE UPDATE OF decision ON doc_comments WHEN NEW.decision='accepted' BEGIN SELECT count(*) FROM e2e_slow a, e2e_slow b, e2e_slow c WHERE a.n+b.n+c.n>0; SELECT RAISE(ABORT,'e2e refused the acceptance'); END",
		]
		: ['DROP TRIGGER IF EXISTS e2e_refuse_accept', 'DROP TABLE IF EXISTS e2e_slow'];
	isolatedDb(['for statement in sys.argv[2:]: connection.execute(statement)'], ...statements);
}

/**
 * Gives a document an editing history that cannot be read, so it opens on the plain-file path. A review ask only
 * names a registered document, which a guidance file is not, so the review bar's plain-file cases use this.
 */
function damageHistory(artifactId: string): void {
	const state = process.env.CORSIA_E2E_STATE_DIR;
	if (process.env.CORSIA_E2E_MOCK !== '1' || !state) throw new Error('Requires isolated E2E mock state');
	fs.mkdirSync(path.join(state, 'documents'), { recursive: true });
	fs.writeFileSync(path.join(state, 'documents', `${createHash('sha256').update(artifactId).digest('hex')}.sqlite`), 'not a database\n'.repeat(64), { flag: 'wx' });
}

export async function setup(page: Page, request: APIRequestContext, info: TestInfo, path_: 'live' | 'plain', { ask = false } = {}) {
	await page.setViewportSize(info.project.name.includes('mobile') ? { width: 393, height: 852 } : { width: 1440, height: 960 });
	const frames = watchLiveFrames(page);
	const doc = await openSuggestionDocument(page, request, BODY, ITEMS, {
		splitWidth: 900,
		...(path_ === 'plain' && !ask ? { placeAt: (owner: string, workspace: string) => {
			execFileSync('git', ['init', '-q', workspace]);
			const directory = `failed-accept-${owner}`;
			fs.mkdirSync(path.join(workspace, 'skills', directory), { recursive: true });
			return `skills/${directory}/SKILL.md`;
		} } : {}),
		...(ask ? { beforeOpen: async ({ ownerId, artifactId }) => {
			if (path_ === 'plain') damageHistory(artifactId);
			raiseAsk(ownerId, artifactId, 'Please review the two suggestions.');
		} } : {}),
	});
	const width = page.viewportSize()!.width;
	// A frame is taken once whatever is opening has opened: only motion that never ends (a spinner) is left running.
	const opened = () => page.evaluate(() => Promise.race([
		Promise.all(document.getAnimations().filter((a) => a.effect?.getComputedTiming().endTime !== Infinity).map((a) => a.finished.catch(() => null))).then(() => null),
		new Promise<null>((done) => setTimeout(() => done(null), 2_000)),
	]));
	const shot = async (name: string) => { await opened(); return page.screenshot({ path: path.join(process.env.UPLOAD_OUT ?? info.outputDir, `${name}-${path_}-${width}.png`), scale: 'css' }); };
	if (path_ === 'live') await expect.poll(() => frames.opened.has(doc.artifactId), { timeout: 20_000 }).toBe(true);
	// A plain document draws only the lines in view, so read the editor's whole text.
	else await expect.poll(() => editorText(page), { timeout: 20_000 }).toContain('The old gate');
	report(`path ${path_} ${width}`, { live: frames.opened.has(doc.artifactId) });
	expect(frames.opened.has(doc.artifactId), 'the case runs on the editing path it names').toBe(path_ === 'live');
	return { ...doc, shot, width };
}

/** Scrolls the line above the change to the upper part of the view and waits until it holds still. */
export async function placeChange(page: Page) {
	await inEditorView(page, (view, above) => {
		const at = view.state.doc.toString().indexOf(above);
		view.dispatch({ effects: view.constructor.scrollIntoView(at, { y: 'start', yMargin: 90 }) });
	}, ABOVE);
	await settled(page);
}

export async function settled(page: Page) {
	await expect(page.locator('.cm-line').filter({ hasText: ABOVE })).toBeVisible();
	await page.waitForFunction(async (above) => {
		const top = () => [...document.querySelectorAll('.cm-line')].find((line) => line.textContent?.includes(above))?.getBoundingClientRect().top;
		const first = top();
		for (let i = 0; i < 20; i += 1) await new Promise(requestAnimationFrame);
		return first !== undefined && first === top();
	}, ABOVE);
}

export type Sample = { t: number; has: boolean; top: number | null; scroll: string; sel: string; domSel: string; arrivals: number; marks: string; error: string; list: boolean };

/** Records what the page shows on every animation frame until `stopSampling`. */
export async function startSampling(page: Page, marker: string) {
	await page.evaluate(({ marker, above }) => {
		const state = { samples: [] as unknown[], on: true };
		(window as unknown as { e2eSampling: typeof state }).e2eSampling = state;
		const frame = () => {
			const content = document.querySelector('.cm-content') as HTMLElement & { cmTile?: { root: { view: any } } };
			const view = content?.cmTile?.root.view;
			const line = [...document.querySelectorAll('.cm-line')].find((el) => el.textContent?.includes(above));
			const scroll: number[] = [];
			for (let el: HTMLElement | null = view?.scrollDOM ?? null; el; el = el.parentElement) if (el.scrollHeight > el.clientHeight + 1) scroll.push(Math.round(el.scrollTop));
			const main = view?.state.selection.main;
			const arrivals = [...document.querySelectorAll('.cm-presence-arrival')];
			state.samples.push({
				t: performance.now(),
				has: !!view && view.state.doc.toString().includes(marker),
				top: line ? Math.round(line.getBoundingClientRect().top * 10) / 10 : null,
				scroll: scroll.join(','),
				sel: main ? JSON.stringify(view.state.sliceDoc(main.from, main.to)) + `@${main.anchor}-${main.head}` : '',
				domSel: String(window.getSelection()),
				arrivals: arrivals.length,
				marks: arrivals.map((el) => el.textContent).join('|'),
				error: [...document.querySelectorAll('.ct-decision-error, .rb-status')].map((el) => el.textContent?.trim()).filter((text) => text && /n’t|not be|could not|applied/.test(text)).join(' / '),
				// Whether the comments, where the card shows its error, are still on screen.
				list: !!document.querySelector('[data-comment-id]')?.getClientRects().length,
			});
			if (state.on) requestAnimationFrame(frame);
		};
		frame();
	}, { marker, above: ABOVE });
}

/**
 * Waits until a second of frames follows the first one showing an error, then returns every frame. A page that
 * never shows one is read for five seconds after the text has gone, or twelve seconds in all, so the other
 * checks still run and say what was seen.
 */
export async function stopSampling(page: Page): Promise<Sample[]> {
	await page.waitForFunction(() => {
		const { samples } = (window as unknown as { e2eSampling: { samples: { t: number; has: boolean; error: string }[] } }).e2eSampling;
		const now = samples[samples.length - 1].t;
		const first = samples.find((sample) => sample.error);
		if (first) return now - first.t >= 1000;
		const landed = samples.findIndex((sample) => sample.has);
		const gone = samples.find((sample, i) => landed >= 0 && i > landed && !sample.has);
		return gone ? now - gone.t >= 5000 : now - samples[0].t >= 12_000;
	}, undefined, { timeout: 30_000 });
	return page.evaluate(() => {
		const state = (window as unknown as { e2eSampling: { samples: Sample[]; on: boolean } }).e2eSampling;
		state.on = false;
		return state.samples;
	});
}

export async function cardOnItsWords(page: Page, doc: Awaited<ReturnType<typeof setup>>, index: number) {
	const id = doc.ids[index];
	await openComments(page);
	await expect.soft(doc.row(id), 'the card is back').toBeVisible();
	await expect.soft(doc.accept(id), 'Accept is enabled').toBeEnabled();
	if (index === 0) {
		const insert = page.locator(`.cm-suggestion-insert[data-suggestion-id="${id}"]`);
		await expect.soft(insert, 'the insertion preview is back').toHaveCount(1);
		const text = await editorText(page);
		expect.soft(text, 'the quoted line is as it was').toContain(`\n${INSERT.quote}\n\nThe old gate`);
	} else {
		await expect.soft(page.locator(`.cm-suggestion-del[data-suggestion-id="${id}"]`), 'the card marks its own words').toHaveText(REPLACE.quote);
	}
	await expect.soft(doc.row(doc.ids[2]), 'the remark beside it is still there').toBeVisible();
	await expect.soft(page.locator('.cm-comment-anchor').filter({ hasText: REMARK.quote }), 'the remark is on its own words').toHaveText(REMARK.quote);
}

/** Opens the comments after a refused Accept and records what the card shows there, before any check can stop the test. */
export async function recordReopened(page: Page, doc: Awaited<ReturnType<typeof setup>>, id: string, marker: string, label: string, name: string) {
	await openComments(page);
	await expect.soft(doc.row(id), 'the card is there on reopening').toBeVisible();
	const accept = doc.accept(id);
	const offered = await accept.count() > 0;
	report(`reopened ${label}`, {
		errors: await page.locator('.ct-decision-error').allInnerTexts(),
		acceptOffered: offered, acceptEnabled: offered && await accept.isEnabled(),
		acceptedTextOnPage: count(await editorText(page), marker), acceptedTextInFile: count(await doc.storedText(), marker),
	});
	await doc.shot(name);
}

/** The text that stayed is drawn once: marked as the suggestion's own, with no preview of the same words beside it. */
export async function previewGone(page: Page, id: string, marker: string) {
	await expect.soft(page.locator(`[data-suggestion-id="${id}"]`), 'no preview is drawn beside the text that stayed').toHaveCount(0);
	await expect.soft(page.locator('.cm-comment-anchor').filter({ hasText: marker }), 'the text that stayed is marked').toHaveCount(1);
}

/** Appends a line to the file from outside as soon as `marker` is in it. */
export async function appendWhenLanded(docPath: string, markers: string[]) {
	await expect.poll(() => { const text = fs.readFileSync(docPath, 'utf8'); return markers.every((marker) => text.includes(marker)); },
		{ intervals: [10], timeout: 20_000, message: 'the accepted text lands in the file' }).toBe(true);
	fs.appendFileSync(docPath, `\n${OUTSIDE}\n`);
}
