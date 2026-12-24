import path from 'node:path';
import { expect, type Locator, type Page, type TestInfo } from '@playwright/test';
import { createThread, loginByUrl, TEST_TOKEN } from './corsia';
import { inContentEditorView, inEditorView } from './liveDocument';
import { enterDocumentEdit } from './documentReading';
import { settled } from './reviewFixtures';

/**
 * The document, layouts and helpers the table-cell editing specs share (`flows/doc-table-cell-*.spec.ts`). Frames for the
 * review pack are written to the folder in CORSIA_CELL_FRAMES, and skipped when it is unset so CI keeps its own artifacts.
 */

export const LONG = 'A long note that keeps going so the table needs more room than a phone has, with more words after it and a few more after those.';
export const DOC = [
	'# Editing table cells', '',
	'Intro paragraph above the tables.', '',
	'| Area | Review note | Preview |', '| --- | --- | --- |',
	'| Navigation | The trailhead sign points the wrong way. | done |',
	'| Signs | Plain words in a cell. | open |',
	`| Wide | ${LONG} | open |`, '',
	'Paragraph below the first table.', '',
	'| Shot | Note |', '| --- | --- |',
	'| ![Mock screen](shots/a.png) | An image inside a cell. |', '',
	'Paragraph below the second table.', '',
].join('\n');

/** The widths each criterion is proven at, each in the browser mode that matches it. */
export const LAYOUTS = [
	{ width: 1440, height: 1000, project: 'chromium-desktop' },
	{ width: 900, height: 1000, project: 'chromium-desktop' },
	{ width: 393, height: 851, project: 'chromium-mobile' },
] as const;
export type Layout = (typeof LAYOUTS)[number];

/** Skips a layout in the browser mode that does not match it, so each width runs once, with or without touch. */
export const onlyIn = (layout: Layout, testInfo: TestInfo) => {
	if (testInfo.project.name !== layout.project) testInfo.skip(true, `${layout.width} runs in ${layout.project}`);
};

export const frame = async (page: Page, name: string) => {
	const frames = process.env.CORSIA_CELL_FRAMES;
	if (!frames) return;
	await page.screenshot({ path: path.join(frames, `${name}.png`), animations: 'disabled' });
};

export type Seeded = { title: string; docPath: string; params: { token: string }; commentId: string | null; threadId: string; artifactId: string };

async function seed(page: Page, text: string, readOnly: boolean) {
	const request = page.request, params = { token: TEST_TOKEN };
	const title = `cell-editing-${Date.now()}-${Math.floor(Math.random() * 1e6)}`;
	const threadId = await createThread(request, title);
	const roots: Array<{ kind: string; path: string }> = (await (await request.get('/api/files/tree', { params })).json()).roots;
	const workspace = roots.find((root) => root.kind === 'workspace')?.path;
	expect(workspace).toEqual(expect.any(String));
	const fileName = `${title}.md`;
	if (readOnly) {
		// Only the generated System projection under .corsia/context is read-only (#3615). This is the projected file that holds a table: read it, never write it.
		const docPath = path.join(workspace!, '.corsia', 'context', 'HOST-ACCESS-BOUNDARY.md');
		const registered = await request.post('/api/files/register', { params, data: { path: docPath, thread_id: threadId } });
		expect(registered.ok(), await registered.text()).toBeTruthy();
		const revision = await request.get('/api/files/revision', { params: { ...params, path: docPath } });
		expect(revision.ok(), await revision.text()).toBeTruthy();
		expect((await revision.json()).writable, `${docPath} is read-only`).toBe(false);
		return { title, fileName: path.basename(docPath), docPath, params, threadId, artifactId: (await registered.json()).artifact.id as string };
	}
	const docPath = path.join(workspace!, fileName);
	const seeded = await request.put('/api/files/content', { params, data: { path: docPath, text, thread_id: threadId, create: true } });
	expect(seeded.ok(), await seeded.text()).toBeTruthy();
	return { title, fileName, docPath, params, threadId, artifactId: (await seeded.json()).artifact.id as string };
}

/** The one settle helper, shared with the review specs: waits out every animation and transition that ends (the sidebar's slide, a button's pop, a sheet's late slide-in). */
export { settled };

/**
 * Resolves once the phone sheet around `target`, if it is in one, has finished sliding in. `settled` cannot tell: the sheet's
 * real slide is started a frame after the sheet is in the document, and a snapshot taken before that holds only finished
 * zero-length placeholders, so it returns while the sheet is still moving. A sheet at rest has no transform on its wrapper.
 */
export const sheetAtRest = (target: Locator) => target.evaluate((el) => new Promise<void>((resolve) => {
	const motion = el.closest('.drawer-motion');
	const check = () => (!motion || getComputedStyle(motion).transform === 'none' ? resolve() : requestAnimationFrame(check));
	check();
}));

/** Seed the document (and, when writable, a comment on `quoted`, words in one table cell by default), then open it in the canvas at `layout`. */
export async function openTableDocument(page: Page, layout: { width: number; height: number }, { readOnly = false, text = DOC, quoted = 'trailhead sign points the wrong way', editing = true } = {}): Promise<Seeded> {
	await page.setViewportSize({ width: layout.width, height: layout.height });
	await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'no-preference' });
	const doc = await seed(page, text, readOnly);
	let commentId: string | null = null;
	if (!readOnly) {
		const from = text.indexOf(quoted);
		const created = await page.request.post(`/api/artifacts/${doc.artifactId}/comments`, {
			params: doc.params,
			data: { body: 'Which way does it point now?', anchor_text: quoted, from_off: from, to_off: from + quoted.length, delivery_policy: 'immediate' }
		});
		expect(created.ok(), await created.text()).toBeTruthy();
		commentId = (await created.json()).comment.id as string;
	}
	await page.addInitScript(({ threadId, docPath, fileName, artifactId }) => {
		localStorage.setItem('corsia:artifactWorkspace:v1', JSON.stringify({
			threads: { [threadId]: { tabs: [{ instanceId: 'edit-tab', artifactId, path: docPath, title: fileName, loadedRevision: null, latestRevision: null, status: 'loading' }], activeTabId: 'edit-tab', visible: true, activeSurface: 'artifact' } }, splitWidth: null,
		}));
	}, doc);
	await loginByUrl(page, { waitForComposer: false });
	// At phone width the thread list is behind the sidebar, so it is opened before the document is chosen.
	if (layout.width <= 768) await page.getByRole('button', { name: 'Toggle sidebar' }).click();
	await page.getByText(doc.title, { exact: true }).first().click();
	await expect(page.locator('.cm-md-table table').first()).toBeVisible({ timeout: 20_000 });
	// At phone width choosing the document closes the sidebar, and the page slides back into place after the table is drawn.
	// An action taken during that slide finds its target moving, and Playwright scrolls the document to bring it into view.
	await settled(page);
	// Existing cell-editing journeys explicitly choose Edit on touch; Reading journeys opt out.
	if (editing && !readOnly) await enterDocumentEdit(page);
	return { title: doc.title, docPath: doc.docPath, params: doc.params, commentId, threadId: doc.threadId, artifactId: doc.artifactId };
}

export const savedText = async (page: Page, { docPath, params }: Seeded) => {
	const stored = await page.request.get('/api/files/content', { params: { ...params, path: docPath } });
	expect(stored.ok(), await stored.text()).toBeTruthy();
	return (await stored.json()).text as string;
};

/** Wait for the editor's autosave to reach the file, so a read-back proves what the reader left on screen. */
export async function savedContaining(page: Page, seeded: Seeded, needle: string) {
	await expect.poll(() => savedText(page, seeded), { message: `the saved file holds ${needle}`, timeout: 20_000 }).toContain(needle);
}

/** The saved file's line that starts with `start`, once the file holds `needle`. */
export async function savedRow(page: Page, seeded: Seeded, needle: string, start: string) {
	await savedContaining(page, seeded, needle);
	return (await savedText(page, seeded)).split('\n').find((line) => line.startsWith(start));
}

/**
 * The keys a person on this page's platform presses. CodeMirror reads `Mod` and its caret bindings off the page's
 * `navigator.platform`, which these projects emulate (Windows, Android), not the machine the test runs on. Redo is the
 * one prose answers to there: Ctrl+Y off a Mac, Cmd+Shift+Z on one.
 */
export async function keysOf(page: Page) {
	const mac = await page.evaluate(() => /Mac|iPhone|iPad/.test(navigator.platform));
	return mac
		? { mac, mod: 'Meta', redo: 'Meta+Shift+z', docStart: 'Meta+ArrowUp', docEnd: 'Meta+ArrowDown', wordLeft: 'Alt+ArrowLeft', lineStart: ['Home', 'Meta+ArrowLeft'], lineEnd: ['End', 'Meta+ArrowRight'] }
		: { mac, mod: 'Control', redo: 'Control+y', docStart: 'Control+Home', docEnd: 'Control+End', wordLeft: 'Control+ArrowLeft', lineStart: ['Home'], lineEnd: ['End'] };
}

/** A paste the way the browser delivers one: to the focused element, carrying the clipboard's text. */
export const paste = (page: Page, text: string) => page.evaluate((text) => {
	const data = new DataTransfer();
	data.setData('text/plain', text);
	document.activeElement?.dispatchEvent(new ClipboardEvent('paste', { clipboardData: data, bubbles: true, cancelable: true }));
}, text);

export async function scrollEditorToText(page: Page, text: string) {
	await inEditorView(page, (view, needle) => {
		const at = view.state.doc.toString().indexOf(needle);
		if (at < 0) throw new Error(`No "${needle}" in document`);
		view.dispatch({ effects: view.constructor.scrollIntoView(at, { y: 'center' }) });
	}, text);
}

export const firstTable = (page: Page) => page.locator('.cm-md-table table').first();
export const cell = (page: Page, row: number, col: number) => firstTable(page).locator('tr').nth(row).locator('td, th').nth(col);
export const editorIn = (page: Page) => page.locator('.cm-md-cell-editor .cm-editor');
export const cellContent = (page: Page) => page.locator('.cm-md-cell-editor .cm-content');

/** Send a long touch to the cell, then select the same word through the editor. The plain contenteditable control in
 * CI run 44216464622 shows that synthetic touch alone does not select text in this environment. */
export async function longPressThenSelect(root: Locator, words: string) {
	const page = root.page();
	const point = await root.evaluate((el, words) => {
		const walk = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
		for (let node = walk.nextNode(); node; node = walk.nextNode()) {
			const at = node.textContent!.indexOf(words);
			if (at < 0) continue;
			const range = document.createRange();
			range.setStart(node, at);
			range.setEnd(node, at + words.length);
			const r = range.getBoundingClientRect();
			return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
		}
		return null;
	}, words);
	expect(point, `"${words}" is drawn`).not.toBeNull();
	await root.evaluate((el) => {
		const events: Array<{ event: Event; inside: boolean }> = [];
		const listener = (event: Event) => {
			events.push({ event, inside: el.contains(event.target as Node) });
		};
		(window as any).__cellTouchProbe = { events, listener };
		window.addEventListener('touchstart', listener, true);
		window.addEventListener('touchend', listener, true);
	});
	const session = await page.context().newCDPSession(page);
	try {
		await session.send('Input.synthesizeTapGesture', { x: point!.x, y: point!.y, duration: 1000, gestureSourceType: 'touch' });
	} finally {
		await session.detach();
	}
	const events = await root.evaluate(() => {
		const probe = (window as any).__cellTouchProbe;
		window.removeEventListener('touchstart', probe.listener, true);
		window.removeEventListener('touchend', probe.listener, true);
		delete (window as any).__cellTouchProbe;
		return probe.events.map(({ event, inside }: { event: Event; inside: boolean }) => ({
			type: event.type, inside, prevented: event.defaultPrevented,
		}));
	});
	expect(events).toEqual([
		{ type: 'touchstart', inside: true, prevented: false },
		{ type: 'touchend', inside: true, prevented: false },
	]);
	await inContentEditorView(root, (view, text) => {
		const at = view.state.doc.toString().indexOf(text);
		if (at < 0) throw new Error(`No "${text}" in cell editor`);
		view.dispatch({ selection: { anchor: at, head: at + text.length } });
		view.focus();
	}, words);
}

/**
 * The open cell's editor lies inside the cell it edits, with the caret inside both, and covers nothing of the row below:
 * the numbers the review frames are checked by.
 */
export async function editorInCell(page: Page, target: Locator) {
	await expect(editorIn(page)).toBeVisible();
	await expect(cellContent(page)).toBeFocused();
	// The editor is one element that moves from cell to cell, so it is already drawn and focused when Tab or Enter is
	// pressed; its boxes are read until it has reached the cell it moved to, and a layer left elsewhere still fails.
	let e = { x: 0, y: 0, width: 0, height: 0 }, b = e;
	await expect(async () => {
		const [editor, box] = await Promise.all([editorIn(page).boundingBox(), target.boundingBox()]);
		expect(editor, 'the editor is drawn').not.toBeNull();
		expect(box, 'the cell is drawn').not.toBeNull();
		[e, b] = [editor!, box!];
		expect(e.x, 'the editor starts inside the cell').toBeGreaterThanOrEqual(b.x - 1);
		expect(e.y).toBeGreaterThanOrEqual(b.y - 1);
		expect(e.x + e.width, 'and ends inside it').toBeLessThanOrEqual(b.x + b.width + 1);
		expect(e.y + e.height, 'and covers nothing of the row below').toBeLessThanOrEqual(b.y + b.height + 1);
	}).toPass({ timeout: 5_000 });
	// The rest is read in one frame, once the layer has had its frame to follow the cell: read across separate calls, a cell
	// that moved in between (a notice drawn above the editor, a redraw) would be compared with an editor not yet moved.
	const read = await page.evaluate(async ([content, td]) => {
		await new Promise((done) => requestAnimationFrame(done));
		const selection = document.getSelection();
		let rect: { left: number; top: number; height: number } | null = selection?.rangeCount ? (selection.getRangeAt(0).getClientRects()[0] ?? selection.getRangeAt(0).getBoundingClientRect()) : null;
		// An empty cell's line holds no text, so a range there has no box; the caret is drawn at the start of that line's content.
		if (rect && rect.left === 0 && rect.top === 0 && rect.height === 0 && selection!.isCollapsed) {
			const node = selection!.focusNode!, line = (node instanceof Element ? node : node.parentElement)!.closest('.cm-line');
			if (line && content!.contains(line) && !line.textContent) {
				const box = line.getBoundingClientRect(), style = getComputedStyle(line);
				const pad = parseFloat(style.paddingTop), lineHeight = parseFloat(style.lineHeight) || box.height - pad - parseFloat(style.paddingBottom);
				rect = { left: box.left + parseFloat(style.paddingLeft), top: box.top + pad, height: lineHeight };
			}
		}
		// The editor's text is drawn where the cell draws it: the same first character at the same place, on as many lines.
		// The place is both ways: a cell in a row made tall by another is drawn at its vertical alignment, not at the top.
		const drawn = (el: Element) => {
			// Read off the text alone: the boxes of the elements holding it (the editor's line, a comment's mark) are not lines.
			const range = document.createRange(), bottoms = new Set<number>();
			let first: DOMRect | null = null;
			const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
			for (let node = walker.nextNode(); node; node = walker.nextNode()) {
				const text = node.textContent!, at = text.search(/\S/);
				if (at < 0) continue;
				range.setStart(node, at);
				range.setEnd(node, text.trimEnd().length);
				for (const line of range.getClientRects()) if (line.width > 0) bottoms.add(Math.round(line.bottom));
				// The first character that is not padding, measured on its own.
				range.setEnd(node, at + 1);
				first ??= range.getBoundingClientRect();
			}
			return { left: first?.left ?? 0, top: first?.top ?? 0, lines: bottoms.size };
		};
		const box = td!.getBoundingClientRect();
		return {
			cell: { x: box.left, y: box.top, width: box.width, height: box.height },
			caret: rect && { x: rect.left, y: rect.top, height: rect.height },
			text: drawn(content!), under: drawn(td!),
		};
	}, [await cellContent(page).elementHandle(), await target.elementHandle()] as const);
	const { caret, text, under } = read;
	b = read.cell;
	expect(caret, 'the caret is placed').not.toBeNull();
	expect(caret!.x, 'the caret is inside the cell').toBeGreaterThanOrEqual(b.x - 1);
	expect(caret!.x).toBeLessThanOrEqual(b.x + b.width + 1);
	expect(caret!.y).toBeGreaterThanOrEqual(b.y - 1);
	expect(caret!.y + caret!.height).toBeLessThanOrEqual(b.y + b.height + 1);
	expect(Math.abs(text.left - under.left), 'the text starts where the cell draws it').toBeLessThanOrEqual(1);
	expect(Math.abs(text.top - under.top), 'at the same height').toBeLessThanOrEqual(1);
	expect(text.lines, 'and wraps onto as many lines').toBe(under.lines);
	return { editor: e, cell: b };
}
